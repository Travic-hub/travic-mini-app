import {
  Slice, StateInit, WalletContractV1R1, WalletContractV1R2, WalletContractV1R3,
  WalletContractV2R1, WalletContractV2R2, WalletContractV3R1, WalletContractV3R2,
  WalletContractV4 as WalletContractV4R2, WalletContractV5Beta, WalletContractV5R1
} from '@ton/ton';
import { Buffer } from 'buffer';
import { WalletContractV4R1 } from './wallet-contract-v4-r1.js';

const knownWallets = [
  { contract: WalletContractV1R1, loadData: (s: Slice) => (s: Slice) => { s.loadUint(32); return { publicKey: s.loadBuffer(32) }; } },
  { contract: WalletContractV1R2, loadData: (s: Slice) => (s: Slice) => { s.loadUint(32); return { publicKey: s.loadBuffer(32) }; } },
  { contract: WalletContractV1R3, loadData: (s: Slice) => ({ publicKey: s.loadBuffer(32) }), offset: 32 },
  { contract: WalletContractV2R1, loadData: (s: Slice) => ({ publicKey: s.loadBuffer(32) }), offset: 32 },
  { contract: WalletContractV2R2, loadData: (s: Slice) => ({ publicKey: s.loadBuffer(32) }), offset: 32 },
  { contract: WalletContractV3R1, loadData: (s: Slice) => { s.loadUint(32); s.loadUint(32); return { publicKey: s.loadBuffer(32) }; } },
  { contract: WalletContractV3R2, loadData: (s: Slice) => { s.loadUint(32); s.loadUint(32); return { publicKey: s.loadBuffer(32) }; } },
  { contract: WalletContractV4R1, loadData: (s: Slice) => { s.loadUint(32); s.loadUint(32); return { publicKey: s.loadBuffer(32) }; } },
  { contract: WalletContractV4R2, loadData: (s: Slice) => { s.loadUint(32); s.loadUint(32); return { publicKey: s.loadBuffer(32) }; } },
  { contract: WalletContractV5Beta, loadData: (s: Slice) => { s.loadBoolean(); s.loadUint(32); s.loadUintBig(80); return { publicKey: s.loadBuffer(32) }; } },
  { contract: WalletContractV5R1, loadData: (s: Slice) => { s.loadBoolean(); s.loadUint(32); s.loadUint(32); return { publicKey: s.loadBuffer(32) }; } }
].map(({ contract, loadData }) => ({
  wallet: contract.create({ workchain: 0, publicKey: Buffer.alloc(32) }),
  loadData
}));

export function tryParsePublicKey(stateInit: StateInit): Buffer | null {
  if (!stateInit.code || !stateInit.data) return null;
  for (const { wallet, loadData } of knownWallets) {
    try {
      if (wallet.init.code.equals(stateInit.code)) {
        const slice = stateInit.data.beginParse();
        // Sequence and wallet-id fields are part of each known wallet's data layout.
        const data = loadData(slice);
        return data.publicKey;
      }
    } catch {}
  }
  return null;
}
