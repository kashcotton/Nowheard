const QUALITY = 16;
const SPEED = 5;
const LEVEL = 42;
let enc = null;

function units(bytes) {
  const starts = [];
  for (let i = 0; i + 2 < bytes.length; i++) {
    if (bytes[i] === 0 && bytes[i + 1] === 0 && bytes[i + 2] === 1) { starts.push(i); i += 2; }
  }
  return starts.map((s, i) => {
    let end = i + 1 < starts.length ? starts[i + 1] : bytes.length;
    while (i + 1 < starts.length && end > s + 3 && bytes[end - 1] === 0) end--;
    return bytes.subarray(s + 3, end);
  });
}

function pack(list) {
  const out = new Uint8Array(list.reduce((n, u) => n + u.length + 4, 0));
  const view = new DataView(out.buffer);
  let at = 0;
  for (const u of list) {
    view.setUint32(at, u.length);
    out.set(u, at + 4);
    at += u.length + 4;
  }
  return out;
}

function describe(sps, pps) {
  sps[3] = LEVEL;
  return Uint8Array.of(1, sps[1], sps[2], sps[3], 0xff, 0xe1, sps.length >> 8, sps.length & 255, ...sps, 1, pps.length >> 8, pps.length & 255, ...pps);
}

async function open({ url, width, height }) {
  const res = await fetch(url);
  if (!res.ok) throw new Error('encoder file missing');
  const { instance } = await WebAssembly.instantiate(await res.arrayBuffer(), {});
  instance.exports._initialize();
  const failed = instance.exports.setup(width, height, 0);
  if (failed) throw new Error('encoder setup ' + failed);
  enc = instance.exports;
}

function encode({ index, key, pixels }) {
  if (key) enc.restart();
  new Uint8Array(enc.memory.buffer).set(new Uint8Array(pixels), enc.pixels());
  const failed = enc.encode(key ? 1 : 0, QUALITY, SPEED);
  if (failed) throw new Error('encoder frame ' + failed);
  const at = enc.output();
  const list = units(new Uint8Array(enc.memory.buffer).slice(at, at + enc.output_size()));
  const kind = (u) => u[0] & 31;
  const sps = list.find((u) => kind(u) === 7);
  const pps = list.find((u) => kind(u) === 8);
  const data = pack(list.filter((u) => kind(u) !== 7 && kind(u) !== 8));
  postMessage({ index, key, data, desc: sps && pps ? describe(sps, pps) : null }, [data.buffer]);
}

onmessage = async (e) => {
  try {
    if (e.data.url) {
      await open(e.data);
      postMessage({ ready: true });
    } else {
      encode(e.data);
    }
  } catch (err) {
    postMessage({ error: String((err && err.message) || err) });
  }
};
