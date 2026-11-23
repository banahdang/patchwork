// Camera frame capture with raw WebGL2 (T-005 feature 4).
//
// The WebXR camera image is an opaque WebGLTexture that is only valid inside the
// XR animation-frame callback (Raw Camera Access spec). So, inside that callback:
//   1. draw it into our own RGBA8 framebuffer at the stored size (cap_scale),
//      sampling with v flipped, so that framebuffer row 0 holds the TOP image row;
//   2. readPixels into a pixel-pack buffer (async, no GPU stall) + fence.
// On later frames poll() maps finished buffers: rows come out top-down already,
// which is what intrinsics.json and the JPEG need (ADR 0001 3.3/3.5).
//
// Texture convention assumed: GL (texel v = 0 is the bottom image row), as for any
// GPU-produced texture and as the ADR 5.2 pseudo-code assumes. The PiP uses the
// same convention; the on-device check is that the HUD thumbnail (decoded from the
// saved JPEG) is upright (README "real-device checks").
//
// The caller must call renderer.resetState() after capture()/poll() because three.js
// caches GL state.

const VS = `#version 300 es
uniform float uFlipY;
out vec2 vUv;
void main() {
  vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  vUv = vec2(p.x, uFlipY > 0.5 ? 1.0 - p.y : p.y);
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}`;

const FS = `#version 300 es
precision mediump float;
uniform sampler2D uTex;
in vec2 vUv;
out vec4 outColor;
void main() { outColor = vec4(texture(uTex, vUv).rgb, 1.0); }`;

function compile(gl, type, src) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || 'shader compile failed');
  return s;
}

export class CameraCapture {
  constructor(gl) {
    if (!(typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext)) {
      throw new Error('WebGL2 required for camera capture');
    }
    this.gl = gl;
    const prog = gl.createProgram();
    gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, VS));
    gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, FS));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || 'link failed');
    this.prog = prog;
    this.uTex = gl.getUniformLocation(prog, 'uTex');
    this.uFlipY = gl.getUniformLocation(prog, 'uFlipY');
    this.vao = gl.createVertexArray();
    this.fbo = null;
    this.color = null;
    this.size = [0, 0];
    this.pbos = []; // free pixel-pack buffers {buf, bytes}
    this.pending = [];
    this.stats = { captured: 0, completed: 0, forced: 0, lost: 0 };
  }

  _ensureTarget(w, h) {
    const gl = this.gl;
    if (this.fbo && this.size[0] === w && this.size[1] === h) return;
    if (this.fbo) {
      gl.deleteFramebuffer(this.fbo);
      gl.deleteTexture(this.color);
    }
    this.color = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.color);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, w, h);
    this.fbo = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.color, 0);
    const st = gl.checkFramebufferStatus(gl.FRAMEBUFFER);
    if (st !== gl.FRAMEBUFFER_COMPLETE) throw new Error(`capture framebuffer incomplete: 0x${st.toString(16)}`);
    this.size = [w, h];
  }

  _pbo(bytes) {
    const gl = this.gl;
    const i = this.pbos.findIndex((p) => p.bytes === bytes);
    if (i >= 0) return this.pbos.splice(i, 1)[0];
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.PIXEL_PACK_BUFFER, buf);
    gl.bufferData(gl.PIXEL_PACK_BUFFER, bytes, gl.STREAM_READ);
    gl.bindBuffer(gl.PIXEL_PACK_BUFFER, null);
    return { buf, bytes };
  }

  /**
   * Draw the camera texture into the capture framebuffer and start an async read.
   * @param srcTex WebGLTexture (XRWebGLBinding.getCameraImage or the mock texture)
   * @param ticket recorder ticket (w, h = stored image size)
   */
  capture(srcTex, ticket) {
    const gl = this.gl;
    const { w, h } = ticket;
    this._ensureTarget(w, h);
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo);
    gl.viewport(0, 0, w, h);
    gl.disable(gl.BLEND);
    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.STENCIL_TEST);
    gl.disable(gl.CULL_FACE);
    gl.disable(gl.SCISSOR_TEST);
    gl.colorMask(true, true, true, true);
    gl.useProgram(this.prog);
    gl.bindVertexArray(this.vao);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, srcTex);
    gl.uniform1i(this.uTex, 0);
    gl.uniform1f(this.uFlipY, 1);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    const bytes = w * h * 4;
    const pbo = this._pbo(bytes);
    gl.bindBuffer(gl.PIXEL_PACK_BUFFER, pbo.buf);
    gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, 0);
    gl.bindBuffer(gl.PIXEL_PACK_BUFFER, null);
    const sync = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
    gl.flush();
    gl.bindVertexArray(null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    this.pending.push({ ticket, pbo, sync, w, h, t0: performance.now() });
    this.stats.captured += 1;
  }

  /** Collect finished reads. Returns [{ticket, pixels: Uint8Array (RGBA, rows top-down)}]. */
  poll(forceAfterMs = 400) {
    const gl = this.gl;
    const out = [];
    const keep = [];
    for (const p of this.pending) {
      const st = gl.clientWaitSync(p.sync, 0, 0);
      const ready = st === gl.ALREADY_SIGNALED || st === gl.CONDITION_SATISFIED;
      const force = !ready && performance.now() - p.t0 > forceAfterMs;
      if (st === gl.WAIT_FAILED) {
        this.stats.lost += 1;
        gl.deleteSync(p.sync);
        this.pbos.push(p.pbo);
        out.push({ ticket: p.ticket, pixels: null });
        continue;
      }
      if (!ready && !force) {
        keep.push(p);
        continue;
      }
      if (force) this.stats.forced += 1;
      const pixels = new Uint8Array(p.w * p.h * 4);
      gl.bindBuffer(gl.PIXEL_PACK_BUFFER, p.pbo.buf);
      gl.getBufferSubData(gl.PIXEL_PACK_BUFFER, 0, pixels);
      gl.bindBuffer(gl.PIXEL_PACK_BUFFER, null);
      gl.deleteSync(p.sync);
      this.pbos.push(p.pbo);
      this.stats.completed += 1;
      out.push({ ticket: p.ticket, pixels });
    }
    this.pending = keep;
    while (this.pbos.length > 6) this.gl.deleteBuffer(this.pbos.shift().buf);
    return out;
  }

  /** Drop everything in flight (context loss, session end). */
  reset() {
    const gl = this.gl;
    for (const p of this.pending) {
      try {
        gl.deleteSync(p.sync);
      } catch {
        /* context lost */
      }
    }
    const dropped = this.pending.map((p) => p.ticket);
    this.pending = [];
    return dropped;
  }
}
