// PATCHWORK P0 report viewer: three.js + Spark (both MIT). Bundled into vendor/viewer.bundle.js by build.sh.
// window.PatchworkViewer.mount(canvasParent, {bytes: Uint8Array, type: "spz"|"ply", cameras: [[x,y,z],...]})
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { SparkRenderer, SplatMesh } from "@sparkjsdev/spark";

function mount(parent, opts) {
  const w = parent.clientWidth || 640;
  const h = parent.clientHeight || 400;
  const renderer = new THREE.WebGLRenderer({ antialias: false, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(w, h);
  parent.innerHTML = "";
  parent.appendChild(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x15181d);
  const camera = new THREE.PerspectiveCamera(60, w / h, 0.01, 1000);
  const spark = new SparkRenderer({ renderer });
  scene.add(spark);
  const mesh = new SplatMesh({ fileBytes: opts.bytes, fileType: opts.type || "spz" });
  scene.add(mesh);
  // camera path (session y-up frame) as a thin line, if given
  if (opts.cameras && opts.cameras.length > 1) {
    const g = new THREE.BufferGeometry().setFromPoints(opts.cameras.map((p) => new THREE.Vector3(p[0], p[1], p[2])));
    scene.add(new THREE.Line(g, new THREE.LineBasicMaterial({ color: 0xffcc33 })));
  }
  const controls = new OrbitControls(camera, renderer.domElement);
  const c = opts.center || [0, 0, 0];
  const start = opts.start || [c[0], c[1] + 4, c[2] + 12];
  camera.position.set(start[0], start[1], start[2]);
  controls.target.set(c[0], c[1], c[2]);
  controls.update();
  let frames = 0;
  renderer.setAnimationLoop(() => {
    controls.update();
    renderer.render(scene, camera);
    frames += 1;
    parent.dataset.frames = String(frames);
  });
  mesh.initialized.then(() => { parent.dataset.loaded = "1"; }).catch((e) => { parent.dataset.error = String(e); });
  const ro = new ResizeObserver(() => {
    const W = parent.clientWidth, H = parent.clientHeight;
    if (W && H) { renderer.setSize(W, H); camera.aspect = W / H; camera.updateProjectionMatrix(); }
  });
  ro.observe(parent);
  return { dispose() { renderer.setAnimationLoop(null); ro.disconnect(); renderer.dispose(); } };
}

window.PatchworkViewer = { mount, versions: { three: THREE.REVISION } };
