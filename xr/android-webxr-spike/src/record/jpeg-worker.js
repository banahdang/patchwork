// JPEG encoder worker: RGBA pixels (rows top-down) -> JPEG Blob.
// Keeps encoding off the XR thread. Storage stays on the main thread (one owner).
let canvas = null;
let ctx = null;

self.onmessage = async (e) => {
  const { id, w, h, buffer, quality } = e.data;
  try {
    if (!canvas || canvas.width !== w || canvas.height !== h) {
      canvas = new OffscreenCanvas(w, h);
      ctx = canvas.getContext('2d', { alpha: false });
    }
    ctx.putImageData(new ImageData(new Uint8ClampedArray(buffer), w, h), 0, 0);
    const blob = await canvas.convertToBlob({ type: 'image/jpeg', quality });
    self.postMessage({ id, blob });
  } catch (err) {
    self.postMessage({ id, error: String(err?.message || err) });
  }
};
