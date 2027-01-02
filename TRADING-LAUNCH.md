# TRAVIC trading and wallet listing launch

## Verified token identity

- Name: TRAVIC
- Symbol: TRAV
- Network: TON Mainnet
- Decimals: 9
- Jetton master (friendly): EQCKxE-GKy0D1LqLh2ztE8AsxEnfWVkN6rJkixbjOfBtmTVp
- Jetton master (raw): 0:8ac44f862b2d03d4ba8b876ced13c02cc449df59590deab2648b16e339f06d99
- Treasury/admin wallet: UQBwfvWKP9RRiT1b4XyUUTtLqXhUYi9g4Ub6AFv_FYQj3jWx

## What is still required for public trading

A token contract alone does not create a market. A TRAV/TON liquidity pool must be created and funded with both assets. No pool or live market price is claimed by this project until the pool is confirmed on-chain.

Recommended initial DEX path:
1. Connect the TRAVIC treasury wallet to STON.fi.
2. Open Pools and create a TRAV/TON pair.
3. Review the initial price implied by the amounts entered.
4. Confirm the pool creation and initial liquidity in the wallet.
5. Verify the pool address and reserves on TON Mainnet.
6. Only then publish a direct swap link and mark trading as live in the Mini App.

Official STON.fi guide: https://help.ston.fi/hc/en-us/articles/28370535096860-End-to-end-guide-list-a-token-on-STON-fi

## Keeper token verification

Keeper (formerly Tonkeeper) uses the public tonkeeper/ton-assets repository for its verified token list. This file is a prepared listing draft. It still needs to be submitted as a pull request to:
https://github.com/tonkeeper/ton-assets

The listing is optional and does not itself create liquidity or guarantee approval. Users can identify the authentic token by checking the Jetton master address above; token name, symbol, and logo alone are not proof of authenticity.

Keeper verification instructions:
https://keeperwallet.helpscoutdocs.com/article/127-tokennftverification
