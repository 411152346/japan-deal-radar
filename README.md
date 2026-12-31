# JP Vault Radar

**Automated, trap-filtered radar for undervalued Japanese secondhand gear** — updated every 6 hours directly from **Yahoo! Auctions Japan** and **PayPay Flea Market**, priced against real Japanese sold medians (*rakusatsu*), and converted to live USD.

Built for Western collectors hunting:
- **Vintage Cameras** (`Nikon FM2`, `Canon AE-1 Program`, `Contax T2`, `Olympus OM-1`, `Ricoh GR III`)
- **Pokémon & TCG** (`Pokémon 151 Booster Box`, `Terastal Festival ex Box`, `One Piece Card Booster Box`, `Pikachu PSA 10`, `Charizard SAR`)
- **JDM Watches** (`Seiko SARB033`, `Seiko Alpinist`, `Grand Seiko`, `King Seiko`, `Casio Oceanus`)
- **Retro Consoles & Audio** (`Sony Walkman WM-D6C`, `Game Boy Advance SP`, `Nintendo 3DS LL`, `PS Vita 2000`, `Technics SL-1200`)

---

## Why Collectors Trust It (Trap-Protection Pipeline)

Most Japan deal scrapers flood feeds with ¥500 camera straps, empty Pokémon boxes, junk-grade bodies, and resealed packs. JP Vault Radar runs every raw listing and sold comp through a multi-stage filter:

1. **Condition & Junk Screening** — Drops `ジャンク`, `USED80`, `動作未確認`, `故障`, `不動`, `破損`, `訳あり`, `現状品`, `カビ`/`クモリ`/`バルサム切れ`, and `1円スタート` auction bait.
2. **Category-Specific Accessory & Scam Bans** — Removes straps, lens caps, body caps, empty boxes (`空箱`/`箱のみ`), single packs (`1パック`/`バラ`), *oripa* lotteries (`オリパ`), re-shrink flags (`再シュリンク`/`サーチ`), foreign-language TCG reprints (`英語版`/`韓国版`), watch straps/buckles/links/dials, and console shells/chargers/software-only listings.
3. **Price Floor & IQR Outlier Cleaning** — Applies per-model JPY price bounds and removes IQR outliers before computing `soldMedianJpy` (minimum 5 clean sold samples required).
4. **Credible Discount Band (`-5%` to `-60%`)** — Rejects >75% below-median anomalies (typically mislabeled items, empty boxes, or phishing listings).
5. **Deterministic English Translation** — Synthesizes concise English titles (`[Model] · [Variant/Spec] · [Condition]`) and structured condition badges while preserving the original Japanese title (`titleJa`) for verification.

---

## Architecture & Zero-Cost Stack

```text
config/watchlist.json      # 4 categories, 20 liquid models, price bounds & extra bans
config/affiliates.json     # Buyee, ZenMarket, FromJapan, eBay Partner Network toggles
scripts/fetch_deals.py     # Pure Python + httpx scraper, filter, translator, RSS/JSON builder
docs/data/deals.json       # Live JSON feed consumed by frontend
docs/feed.xml              # RSS 2.0 feed (top 40 deals)
.github/workflows/update-deals.yml  # Runs every 6 hours, guards against <10 deals
```

### Public Data Sources (No API Keys or Proxies Required)
- **FX Rate**: `https://api.frankfurter.dev/v1/latest?base=USD&symbols=JPY` (fallback: `open.er-api.com`)
- **Yahoo! Auctions Japan**: Active search & closed *rakusatsu* history via `__NEXT_DATA__`
- **PayPay Flea Market**: Active & sold listings via public `/api/v1/search` JSON API

---

## Local Usage

```bash
pip install -r requirements.txt
python3 scripts/fetch_deals.py
```

This regenerates:
- `docs/data/deals.json`
- `docs/feed.xml`

---

## Affiliate & Monetization Configuration

Edit `config/affiliates.json` to enable partner tracking with zero code changes:
- **Buyee**: set `buyee.enabled = true` and `buyee.affiliateParam`
- **ZenMarket**: set `zenmarket.enabled = true` and `zenmarket.refCode`
- **FromJapan**: set `fromJapan.enabled = true` and `fromJapan.affiliateParam`
- **eBay Partner Network**: set `ebayPartnerNetwork.enabled = true` and `ebayPartnerNetwork.campaignId`

---

## License

[MIT](LICENSE)
