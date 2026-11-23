// Main-thread facade for JPEG encoding: a module worker with OffscreenCanvas when
// available, otherwise a main-thread canvas (slower, but still correct).

export class JpegEncoder {
  constructor() {
    this.seq = 0;
    this.waiting = new Map();
    this.worker = null;
    try {
      if (typeof OffscreenCanvas !== 'undefined') {
        this.worker = new Worker(new URL('./jpeg-worker.js', import.meta.url), { type: 'module' });
        this.worker.onmessage = (e) => {
          const { id, blob, error } = e.data;
          const w = this.waiting.get(id);
          this.waiting.delete(id);
          if (!w) return;
          if (error) w.reject(new Error(error));
          else w.resolve(blob);
        };
        this.worker.onerror = (e) => console.error('jpeg worker error', e);
      }
    } catch (e) {
      console.warn('JPEG worker unavailable, using main thread', e);
      this.worker = null;
    }
    this.kind = this.worker ? 'worker' : 'main-thread';
  }

  /** @returns Promise<Blob> */
  encode(pixels, w, h, quality) {
    if (this.worker) {
      const id = ++this.seq;
      return new Promise((resolve, reject) => {
        this.waiting.set(id, { resolve, reject });
        this.worker.postMessage({ id, w, h, buffer: pixels.buffer, quality }, [pixels.buffer]);
      });
    }
    const c = document.createElement('canvas');
    c.width = w;
    c.height = h;
    c.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(pixels.buffer), w, h), 0, 0);
    return new Promise((resolve, reject) => c.toBlob((b) => (b ? resolve(b) : reject(new Error('toBlob failed'))), 'image/jpeg', quality));
  }
}
