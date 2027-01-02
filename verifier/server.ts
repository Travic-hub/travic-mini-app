import { createServer } from 'node:http';
import { timingSafeEqual, createPublicKey, verify as cryptoVerify, createHash } from 'node:crypto';
import { Address, Cell, contractAddress, loadStateInit } from '@ton/ton';
import { Buffer } from 'node:buffer';
import { tryParsePublicKey } from './wallets-data.js';

const secret = process.env.TON_PROOF_INTERNAL_SECRET || '';
const expectedDomain = 'travic-hub.github.io';
const port = Number(process.env.PORT || 10000);

function sameSecret(value: string | undefined) {
  if (!secret || !value) return false;
  const a = Buffer.from(secret);
  const b = Buffer.from(value);
  return a.length === b.length && timingSafeEqual(a, b);
}

async function verify(body: any) {
  try {
    if (body.network !== '-239') return false;
    const p = body.proof;
    if (!p || p.domain?.value !== expectedDomain) return false;
    const domainBytes = Buffer.from(p.domain.value, 'utf8');
    if (p.domain.lengthBytes !== domainBytes.length) return false;
    if (typeof p.payload !== 'string' || p.payload.length < 20 || p.payload.length > 128) return false;
    const now = Math.floor(Date.now() / 1000);
    const timestamp = Number(p.timestamp);
    if (!Number.isSafeInteger(timestamp) || Math.abs(now - timestamp) > 600) return false;
    const stateInit = loadStateInit(Cell.fromBase64(p.state_init).beginParse());
    const address = Address.parse(body.address);
    if (!contractAddress(address.workChain, stateInit).equals(address)) return false;
    const publicKey = tryParsePublicKey(stateInit);
    if (!publicKey || publicKey.length !== 32) return false;
    if (body.public_key !== undefined) {
      if (!/^[0-9a-fA-F]{64}$/.test(body.public_key)) return false;
      if (!publicKey.equals(Buffer.from(body.public_key, 'hex'))) return false;
    }
    const signature = Buffer.from(p.signature, 'base64');
    if (signature.length !== 64) return false;
    const wc = Buffer.alloc(4); wc.writeInt32BE(address.workChain);
    const dl = Buffer.alloc(4); dl.writeUInt32LE(domainBytes.length);
    const ts = Buffer.alloc(8); ts.writeBigUInt64LE(BigInt(timestamp));
    const message = Buffer.concat([
      Buffer.from('ton-proof-item-v2/'), wc, address.hash, dl, domainBytes, ts, Buffer.from(p.payload, 'utf8')
    ]);
    const msgHash = createHash('sha256').update(message).digest();
    const digest = createHash('sha256').update(Buffer.concat([
      Buffer.from([0xff, 0xff]), Buffer.from('ton-connect'), msgHash
    ])).digest();
    const ed25519Key = createPublicKey({
      key: Buffer.concat([Buffer.from('302a300506032b6570032100', 'hex'), publicKey]),
      format: 'der',
      type: 'spki'
    });
    return cryptoVerify(null, digest, ed25519Key, signature);
  } catch {
    return false;
  }
}

const server = createServer(async (req, res) => {
  res.setHeader('content-type', 'application/json');
  if (req.method === 'GET' && req.url === '/health') { res.writeHead(200); res.end(JSON.stringify({ status: 'ok' })); return; }
  if (req.method !== 'POST' || req.url !== '/verify') {
    res.writeHead(404); res.end(JSON.stringify({ error: 'Not found' })); return;
  }
  if (!sameSecret(req.headers['x-travic-internal-secret'] as string | undefined)) {
    res.writeHead(401); res.end(JSON.stringify({ error: 'Unauthorized' })); return;
  }
  let raw = '';
  req.on('data', chunk => { raw += chunk; if (raw.length > 30000) req.destroy(); });
  req.on('end', async () => {
    try {
      const body = JSON.parse(raw);
      const valid = await verify(body);
      res.writeHead(200); res.end(JSON.stringify({ valid }));
    } catch {
      res.writeHead(400); res.end(JSON.stringify({ valid: false }));
    }
  });
});
server.listen(port, '0.0.0.0', () => console.log('TRAVIC TON proof verifier listening on', port));
