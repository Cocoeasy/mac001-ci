// Run in separate Actions steps. The compiler never receives this secret.
'use strict';
const fs = require('node:fs');
const crypto = require('node:crypto');
const blob = 'gpu-cache.bin';
const context = Buffer.from(`mac001-ci:liuqin:turnip-metal:v2:${process.env.PROFILE}`);
const limit = 128 * 1024 * 1024;
const output = name => fs.appendFileSync(process.env.GITHUB_OUTPUT, `${name}=true\n`);
function read(name, max) {
  const stat = fs.lstatSync(name);
  if (!stat.isFile() || stat.nlink !== 1 || stat.size < 1 || stat.size > max) throw Error();
  return fs.readFileSync(name);
}
function run() {
  if (!['base', 'daily'].includes(process.env.PROFILE)) throw Error();
  const hex = process.env.LIUQIN_GPU_CACHE_KEY || '';
  if (!/^[0-9a-fA-F]{64}$/.test(hex)) {
    console.log('GPU cache disabled: dedicated 32-byte key not configured');
    return;
  }
  const key = Buffer.from(hex, 'hex');
  const mode = process.argv[2];
  if (mode === 'open') {
    output('enabled');
    if (!fs.existsSync(blob)) return;
    const data = read(blob, limit + 28);
    const dec = crypto.createDecipheriv('aes-256-gcm', key, data.subarray(0, 12), {authTagLength: 16});
    dec.setAAD(context);
    dec.setAuthTag(data.subarray(-16));
    const plain = Buffer.concat([dec.update(data.subarray(12, -16)), dec.final()]);
    fs.writeFileSync('gpu-in.zip', plain, {flag: 'wx', mode: 0o600});
    const digest = crypto.createHash('sha256').update(plain).digest('hex');
    fs.appendFileSync(process.env.GITHUB_OUTPUT, `digest=${digest}\n`);
  } else if (mode === 'seal' && fs.existsSync('gpu-new.zip')) {
    const plain = read('gpu-new.zip', limit);
    const iv = crypto.randomBytes(12);
    const enc = crypto.createCipheriv('aes-256-gcm', key, iv, {authTagLength: 16});
    enc.setAAD(context);
    const data = Buffer.concat([iv, enc.update(plain), enc.final(), enc.getAuthTag()]);
    fs.writeFileSync('gpu-cache.tmp', data, {flag: 'wx', mode: 0o600});
    fs.renameSync('gpu-cache.tmp', blob);
    output('sealed');
  }
}
try { run(); } catch {
  console.log('GPU cache unavailable or invalid; continuing without reuse');
}
