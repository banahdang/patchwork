// three.js scene for the spike: Spark splats inside a movable "world" group,
// an opaque sky (magic-window remote mode), and the live-camera picture-in-picture.
//
// Locomotion never touches the XR camera: it translates `world` by
// (real - virtual), so WebXR poses stay raw for recording.

import * as THREE from 'three';
import { SparkRenderer, SplatMesh, PackedSplats, setPackedSplat } from '@sparkjsdev/spark';
import { generateStreet } from './procedural-scene.js';

export function createTwinScene(renderer, cfg) {
  const scene = new THREE.Scene();
  const world = new THREE.Group();
  world.name = 'world';
  scene.add(world);

  const spark = new SparkRenderer({ renderer });
  scene.add(spark);

  const sky = makeSky();
  sky.visible = cfg.bg === 'sky';
  scene.add(sky);

  const info = { splatCount: 0, source: '', ready: null, error: null };
  let mesh;
  if (cfg.splat) {
    info.source = cfg.splat;
    mesh = new SplatMesh({ url: cfg.splat });
    mesh.position.fromArray(cfg.splatPos);
    mesh.quaternion.fromArray(cfg.splatQuat);
    if (cfg.splat_flip) mesh.quaternion.premultiply(new THREE.Quaternion(1, 0, 0, 0));
    mesh.scale.setScalar(cfg.splat_scale);
    info.ready = mesh.initialized
      .then(() => {
        info.splatCount = mesh.packedSplats?.numSplats ?? mesh.splats?.getNumSplats?.() ?? 0;
      })
      .catch((e) => {
        info.error = String(e?.message || e);
      });
  } else {
    const n = cfg.n;
    info.source = `procedural street (n=${n}, seed=${cfg.seed})`;
    const packed = new PackedSplats({ maxSplats: n });
    const arr = packed.ensureSplats(n);
    const t0 = performance.now();
    const summary = generateStreet(n, cfg.seed, (i, x, y, z, sx, sy, sz, qx, qy, qz, qw, a, r, g, b) =>
      setPackedSplat(arr, i, x, y, z, sx, sy, sz, qx, qy, qz, qw, a, r, g, b, packed.splatEncoding),
    );
    packed.numSplats = summary.count;
    packed.needsUpdate = true;
    info.splatCount = summary.count;
    info.generateMs = Math.round(performance.now() - t0);
    mesh = new SplatMesh({ packedSplats: packed });
    info.ready = mesh.initialized.then(() => {});
  }
  world.add(mesh);

  const pip = makePip();
  scene.add(pip.mesh);

  return { scene, world, spark, sky, pip, mesh, info };
}

function makeSky() {
  const geo = new THREE.SphereGeometry(500, 32, 16);
  const mat = new THREE.ShaderMaterial({
    side: THREE.BackSide,
    depthWrite: false,
    depthTest: false,
    uniforms: {},
    vertexShader: /* glsl */ `
      varying vec3 vDir;
      void main() {
        vDir = normalize(position);
        vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        gl_Position = p.xyww;
      }`,
    fragmentShader: /* glsl */ `
      varying vec3 vDir;
      void main() {
        float h = clamp(vDir.y * 0.5 + 0.5, 0.0, 1.0);
        vec3 horizon = vec3(0.86, 0.90, 0.94);
        vec3 zenith = vec3(0.36, 0.58, 0.86);
        vec3 ground = vec3(0.32, 0.30, 0.28);
        vec3 c = vDir.y >= 0.0 ? mix(horizon, zenith, pow(vDir.y, 0.6)) : mix(horizon, ground, pow(-vDir.y, 0.4));
        gl_FragColor = vec4(c, 1.0);
      }`,
  });
  const m = new THREE.Mesh(geo, mat);
  m.name = 'sky';
  m.renderOrder = -1000;
  m.frustumCulled = false;
  m.onBeforeRender = (_r, _s, camera) => {
    m.position.setFromMatrixPosition(camera.matrixWorld);
    m.updateMatrixWorld();
  };
  return m;
}

/**
 * Live camera picture-in-picture (06 doc 6: the real room must stay visible).
 * A small quad fixed to the camera, bottom-left of the view. It samples the
 * WebXR camera texture (three ExternalTexture) in XR, or the mock camera canvas.
 * Assumed texture convention: GL (v = 0 is the bottom row of the image). The same
 * convention is used by the frame capture, so an upright PiP means upright JPEGs.
 */
function makePip() {
  // transparent: true puts the quad in three's transparent pass, which runs after
  // the Spark splat mesh (also transparent); renderOrder then draws it last = on top.
  const mat = new THREE.ShaderMaterial({
    depthTest: false,
    depthWrite: false,
    transparent: true,
    uniforms: { tCam: { value: null }, uBorder: { value: new THREE.Color(0xffffff) } },
    vertexShader: /* glsl */ `
      varying vec2 vUv;
      void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: /* glsl */ `
      uniform sampler2D tCam;
      uniform vec3 uBorder;
      varying vec2 vUv;
      void main() {
        vec2 e = min(vUv, 1.0 - vUv);
        if (min(e.x, e.y) < 0.02) { gl_FragColor = vec4(uBorder, 1.0); return; }
        gl_FragColor = vec4(texture2D(tCam, vUv).rgb, 1.0);
      }`,
  });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), mat);
  mesh.name = 'camera-pip';
  mesh.renderOrder = 1000;
  mesh.frustumCulled = false;
  mesh.visible = false;
  const state = { large: false };
  const _m = new THREE.Matrix4();
  return {
    mesh,
    state,
    /**
     * Place the quad in front of the camera.
     * @param m4 camera->world 4x4 (column-major array, XR view transform or mock pose)
     * @param proj projection matrix (column-major array)
     * @param texture camera texture (three Texture) or null
     * @param aspect camera image width / height
     */
    update(m4, proj, texture, aspect, large) {
      mat.uniforms.tCam.value = texture;
      mesh.visible = Boolean(texture && m4 && proj);
      if (!mesh.visible) return;
      // Left side, below the HUD/banner and above the controls (DOM overlay covers
      // the top ~25% and the bottom ~25% of the phone screen).
      const d = 0.3; // metres in front of the eye
      const halfH = d / proj[5];
      const halfW = d / proj[0];
      const hNdc = large ? 0.9 : 0.5; // fraction of the full screen height x 2
      const h = hNdc * halfH;
      const w = h * aspect;
      const topNdc = 0.45;
      const leftNdc = -0.94;
      _m.fromArray(m4);
      const local = new THREE.Vector3(leftNdc * halfW + w / 2, topNdc * halfH - h / 2, -d);
      mesh.position.copy(local).applyMatrix4(_m);
      mesh.quaternion.setFromRotationMatrix(_m);
      mesh.scale.set(w, h, 1);
      mesh.updateMatrixWorld(true);
    },
  };
}
