// Capture (b): WebXR immersive-ar + camera-access (Chrome on Android with ARCore). Pose and projection matrix per frame.
// Condensed from the T-005 spike (branch wip/t005-spike, xr/android-webxr-spike/src/xr/camera-capture.js):
// the camera texture is only valid inside the XR frame callback, so it is drawn (flipped upright) into our own
// framebuffer there and read back asynchronously. Poses go out as WebXR gives them; the server owns the conventions.

export async function xrSupported() {
  try { return !!(navigator.xr && window.XRWebGLBinding && (await navigator.xr.isSessionSupported('immersive-ar'))); } catch { return false; }
}

const VS = `#version 300 es
out vec2 u; void main(){ vec2 p = vec2(float((gl_VertexID<<1)&2), float(gl_VertexID&2)); u = vec2(p.x, 1.0-p.y); gl_Position = vec4(p*2.0-1.0, 0.0, 1.0); }`;
const FS = `#version 300 es
precision mediump float; uniform sampler2D t; in vec2 u; out vec4 c; void main(){ c = vec4(texture(t,u).rgb, 1.0); }`;

export async function startXR(o) {
  const session = await navigator.xr.requestSession('immersive-ar', { requiredFeatures: ['camera-access'], optionalFeatures: ['local-floor', 'dom-overlay'], domOverlay: { root: o.root } });
  let gl, binding, space, refType = 'local-floor', prog, vao, fbo, tex, size = '';
  try {
    gl = document.createElement('canvas').getContext('webgl2', { xrCompatible: true });
    if (!gl) throw new Error('WebGL2를 쓸 수 없습니다');
    await gl.makeXRCompatible();
    session.updateRenderState({ baseLayer: new XRWebGLLayer(session, gl) });
    binding = new XRWebGLBinding(session, gl);
    try { space = await session.requestReferenceSpace('local-floor'); } catch { refType = 'local'; space = await session.requestReferenceSpace('local'); }
    const sh = (t, s) => { const x = gl.createShader(t); gl.shaderSource(x, s); gl.compileShader(x); return x; };
    prog = gl.createProgram();
    gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(prog);
    vao = gl.createVertexArray(); fbo = gl.createFramebuffer();
  } catch (e) { session.end().catch(() => {}); throw e; }

  let next = 0, live = true, noPose = 0;
  const cv = document.createElement('canvas'), g = cv.getContext('2d', { alpha: false });

  function draw(src, w, h) {
    if (size !== `${w}x${h}`) {
      if (tex) gl.deleteTexture(tex);
      tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex); gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, w, h);
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
      size = `${w}x${h}`;
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo); gl.viewport(0, 0, w, h);
    gl.useProgram(prog); gl.bindVertexArray(vao); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, src);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.PIXEL_PACK_BUFFER, buf); gl.bufferData(gl.PIXEL_PACK_BUFFER, w * h * 4, gl.STREAM_READ);
    gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, 0); gl.bindBuffer(gl.PIXEL_PACK_BUFFER, null);
    const sync = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
    gl.flush(); gl.bindVertexArray(null); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    return new Promise((ok, no) => {
      const t0 = performance.now();
      const poll = () => {
        const s = gl.clientWaitSync(sync, 0, 0);
        if (s === gl.TIMEOUT_EXPIRED && performance.now() - t0 < 400) return setTimeout(poll, 4);
        gl.deleteSync(sync);
        if (s === gl.WAIT_FAILED) { gl.deleteBuffer(buf); return no(new Error('read back failed')); }
        const px = new Uint8ClampedArray(w * h * 4);
        gl.bindBuffer(gl.PIXEL_PACK_BUFFER, buf); gl.getBufferSubData(gl.PIXEL_PACK_BUFFER, 0, px); gl.bindBuffer(gl.PIXEL_PACK_BUFFER, null); gl.deleteBuffer(buf);
        cv.width = w; cv.height = h; g.putImageData(new ImageData(px, w, h), 0, 0);
        cv.toBlob((b) => (b ? ok(b) : no(new Error('jpeg'))), 'image/jpeg', o.quality);
      };
      setTimeout(poll, 4);
    });
  }

  function frame(time, fr) {
    if (!live) return;
    session.requestAnimationFrame(frame);
    gl.bindFramebuffer(gl.FRAMEBUFFER, session.renderState.baseLayer.framebuffer); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); // keep the camera visible
    if (!o.running() || time < next) return;
    const pose = fr.getViewerPose(space), v = pose && pose.views[0];
    if (!v || !v.camera || pose.emulatedPosition) { if (++noPose === 30) o.lost('위치를 잃었습니다. 밝은 곳에서 천천히 움직이세요'); return; }
    noPose = 0;
    next = Math.max(next + 1000 / o.fps, time - 500 / o.fps);
    if (!o.room()) return o.skip();
    const k = Math.min(1, o.side / Math.max(v.camera.width, v.camera.height)), w = Math.round(v.camera.width * k), h = Math.round(v.camera.height * k);
    const p = v.transform.position, q = v.transform.orientation;
    o.sendFrame(draw(binding.getCameraImage(v.camera), w, h), w, h, Math.min(time, performance.now()), 'xr_frame', { pose: { p: [p.x, p.y, p.z], q: [q.x, q.y, q.z, q.w] }, projection: Array.from(v.projectionMatrix) });
  }
  session.requestAnimationFrame(frame);
  session.addEventListener('end', () => { live = false; o.onEnd(); });
  return { refType, raf: (f) => (live ? session.requestAnimationFrame(f) : requestAnimationFrame(f)), stop: () => { live = false; session.end().catch(() => {}); } };
}
