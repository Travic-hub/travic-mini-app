import {
  Slice, StateInit, WalletContractV1R1, WalletContractV1R2, WalletContractV1R3,
  WalletContractV2R1, WalletContractV2R2, WalletContractV3R1, WalletContractV3R2,
  WalletContractV4 as WalletContractV4R2, WalletContractV5Beta, WalletContractV5R1
} from '@ton/ton';
import { Buffer } from 'buffer';
import { WalletContractV4R1 } from './wallet-contract-v4-r1.js';

function loadV1V2(s: Slice) {
  s.loadUint(32);
  return { publicKey: s.loadBuffer(32) };
}
function loadV3(s: Slice) {
  s.loadUint(32); s.loadUint(32);
  return { publicKey: s.loadBuffer(32) };
}
function loadV4(s: Slice) {
  s.loadUint(32); s.loadUint(32);
  return { publicKey: s.loadBuffer(32) };
}
function loadV5Beta(s: Slice) {
  s.loadBoolean(); s.loadUint(32); s.loadUintBig(80);
  return { publicKey: s.loadBuffer(32) };
}
function loadV5(s: Slice) {
  s.loadBoolean(); s.loadUint(32); s.loadUint(32);
  return { publicKey: s.loadBuffer(32) };
}

const knownWallets = [
  { contract: WalletContractV1R1, loadData: loadV1V2 },
  { contract: WalletContractV1R2, loadData: loadV1V2 },
  { contract: WalletContractV1R3, loadData: loadV1V2 },
  { contract: WalletContractV2R1, loadData: loadV1V2 },
  { contract: WalletContractV2R2, loadData: loadV1V2 },
  { contract: WalletContractV3R1, loadData: loadV3 },
  { contract: WalletContractV3R2, loadData: loadV3 },
  { contract: WalletContractV4R1, loadData: loadV4 },
  { contract: WalletContractV4R2, loadData: loadV4 },
  { contract: WalletContractV5Beta, loadData: loadV5Beta },
  { contract: WalletContractV5R1, loadData: loadV5 }
].map(({ contract, loadData }) => ({
  wallet: contract.create({ workchain: 0, publicKey: Buffer.alloc(32) }),
  loadData
}));

export function tryParsePublicKey(stateInit: StateInit): Buffer | null {
  if (!stateInit.code || !stateInit.data) return null;
  for (const { wallet, loadData } of knownWallets) {
    try {
      if (wallet.init.code.equals(stateInit.code)) {
        return loadData(stateInit.data.beginParse()).publicKey;
      }
    } catch {}
  }
  return null;
}
