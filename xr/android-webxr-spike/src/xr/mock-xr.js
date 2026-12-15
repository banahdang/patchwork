// Mock XR source for the desktop / headless test (?mock=1). It produces the same
// per-frame data as the WebXR path: view pose (raw, local-floor), projection
// matrix, camera image size and a camera texture, so the participant pipeline
// (locomotion, shutter, capture, export) runs unchanged without a phone.
// Everything recorded in mock mode is marked SIMULATED (device id 'mock').
//
// The fake camera image is a canvas uploaded with three's default flipY=true, i.e.
// in GL convention (v = 0 = bottom row), the convention assumed for the XR camera
// texture. It shows a red "TOP" band at the top and a blue band at the bottom so a
// flipped JPEG is obvious (and machine-checked in test/smoke_headless.py).

import * as THREE from 'three';
import { mockPose, makeProjection, mockAccel } from './mock-trajectory.js';

export class MockXRSource {
  constructor(renderer, cfg) {
    this.renderer = renderer;
    this.camW = cfg.mock_cam_w;
    this.camH = cfg.mock_cam_h;
    this.proj = makeProjection({ aspect: this.camW / this.camH });
    this.canvas = document.createElement('canvas');
    this.canvas.width = this.camW;
    this.canvas.height = this.camH;
    this.ctx = this.canvas.getContext('2d');
    this.texture = new THREE.CanvasTexture(this.canvas);
    this.texture.colorSpace = THREE.NoColorSpace;
    this.texture.generateMipmaps = false;
    this.texture.minFilter = THREE.LinearFilter;
    this.texture.magFilter = THREE.LinearFilter;
    this.t0 = null;
    this.lastDraw = -1;
    this.script = null; // T-012 simulation: {pose(t), accel(ts)} replaces the looping demo trajectory
  }

  _draw(t, pose) {
    const { ctx, camW: w, camH: h } = this;
    // a pseudo "room" that changes with the view direction
    const q = pose.orientation;
    const yaw = Math.atan2(2 * (q[3] * q[1] + q[0] * q[2]), 1 - 2 * (q[1] * q[1] + q[0] * q[0]));
    const g = ctx.createLinearGradient(0, 0, w, h);
    g.addColorStop(0, '#9aa39a');
    g.addColorStop(1, '#5d6a63');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = 'rgba(255,255,255,0.35)';
    ctx.lineWidth = 2;
    const off = ((yaw / (2 * Math.PI)) * w * 3) % 60;
    for (let x = -60; x < w + 60; x += 60) {
      ctx.beginPath();
      ctx.moveTo(x - off, 0);
      ctx.lineTo(x - off, h);
      ctx.stroke();
    }
    ctx.fillStyle = '#ff0000';
    ctx.fillRect(0, 0, w, Math.round(h * 0.06));
    ctx.fillStyle = '#0000ff';
    ctx.fillRect(0, h - Math.round(h * 0.06), w, Math.round(h * 0.06));
    ctx.fillStyle = '#ffffff';
    ctx.font = `bold ${Math.round(w * 0.09)}px sans-serif`;
    ctx.textAlign = 'center';
    ctx.fillText('TOP ▲ (mock camera)', w / 2, Math.round(h * 0.045));
    ctx.fillText(`t=${t.toFixed(1)} s`, w / 2, h / 2);
    this.texture.needsUpdate = true;
  }

  /** Data for one frame at rAF time tMs (ms). */
  frame(tMs) {
    if (this.t0 === null) this.t0 = tMs;
    const t = (tMs - this.t0) / 1000;
    const pose = this.script ? this.script.pose(t) : mockPose(t);
    if (tMs - this.lastDraw > 90) {
      this._draw(t, pose);
      this.lastDraw = tMs;
      this.renderer.initTexture(this.texture); // upload now so the raw GL texture is current
    }
    const glTex = this.renderer.properties.get(this.texture).__webglTexture || null;
    // accelerometer samples at 60 Hz since the previous frame (slow headless renders
    // still feed the step detector a realistic rate)
    const accel = [];
    const from = this.lastAccelT ?? t - 1 / 60;
    for (let ts = Math.ceil(from * 60 + 1e-9) / 60; ts <= t + 1e-9; ts += 1 / 60) {
      accel.push([tMs / 1000 - (t - ts), ...(this.script ? this.script.accel(ts) : mockAccel(ts, mockPose(ts).inPlace))]);
    }
    this.lastAccelT = t;
    return {
      pose: { position: pose.position, orientation: pose.orientation, matrix: pose.matrix, emulated: false },
      proj: this.proj,
      camW: this.camW,
      camH: this.camH,
      glTex,
      threeTex: this.texture,
      inPlace: pose.inPlace,
      accel, // [[t_s (document timeline), ax, ay, az], ...]
    };
  }
}
