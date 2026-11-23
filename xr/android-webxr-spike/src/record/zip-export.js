// Streaming zip writer for a prepared session export (fflate, MIT).
// JPEGs are stored (already compressed), text files are deflated.
// Images are fetched one at a time from the frame store so a 10-minute session
// never has to sit in memory twice; in the browser the output is folded into
// Blob parts every few MB (Chrome backs large Blobs with disk).

import { Zip, ZipPassThrough, ZipDeflate, strToU8 } from 'fflate';

export class ArraySink {
  constructor() {
    this.chunks = [];
    this.bytes = 0;
  }
  push(chunk) {
    this.chunks.push(chunk);
    this.bytes += chunk.length;
  }
  result() {
    const out = new Uint8Array(this.bytes);
    let o = 0;
    for (const c of this.chunks) {
      out.set(c, o);
      o += c.length;
    }
    return out;
  }
}

export class BlobSink {
  constructor(flushBytes = 8 * 1024 * 1024) {
    this.parts = [];
    this.pending = [];
    this.pendingBytes = 0;
    this.bytes = 0;
    this.flushBytes = flushBytes;
  }
  push(chunk) {
    this.pending.push(chunk);
    this.pendingBytes += chunk.length;
    this.bytes += chunk.length;
    if (this.pendingBytes >= this.flushBytes) this.flush();
  }
  flush() {
    if (this.pending.length) this.parts.push(new Blob(this.pending));
    this.pending = [];
    this.pendingBytes = 0;
  }
  result() {
    this.flush();
    return new Blob(this.parts, { type: 'application/zip' });
  }
}

/**
 * @param prep result of prepareExport (ok === true)
 * @param getImageBytes async (frameId) => Uint8Array (JPEG)
 * @param sink ArraySink | BlobSink
 * @param onProgress (done, total) => void
 */
export async function writeSessionZip(prep, getImageBytes, sink, onProgress = () => {}, mtime = new Date()) {
  let failure = null;
  const zip = new Zip((err, chunk) => {
    if (err) failure = err;
    else if (chunk && chunk.length) sink.push(chunk);
  });
  for (const [path, text] of prep.textFiles) {
    const f = new ZipDeflate(path, { level: 6 });
    f.mtime = mtime;
    zip.add(f);
    f.push(strToU8(text), true);
  }
  const total = prep.images.length;
  for (let i = 0; i < total; i++) {
    const { path, frameId } = prep.images[i];
    const bytes = await getImageBytes(frameId);
    if (!bytes || !bytes.length) throw new Error(`image for frame ${frameId} is missing from the device store`);
    const f = new ZipPassThrough(path);
    f.mtime = mtime;
    zip.add(f);
    f.push(bytes, true);
    if (failure) throw failure;
    if (i % 10 === 0 || i === total - 1) onProgress(i + 1, total);
  }
  zip.end();
  if (failure) throw failure;
  return sink.result();
}
