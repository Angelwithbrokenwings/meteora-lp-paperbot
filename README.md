# Meteora DLMM Memecoin LP Paper Trading Bot

Bot paper trading (simulasi real-time & backtest) untuk strategi LP memecoin Solana di **Meteora DLMM**, dibangun berdasarkan reverse-engineering perilaku on-chain wallet LP 0-bulan-merah (Desember 2026):
- `6pjpQrfJvoqSoD7DH5pJgiSdNT73t4TvDYCZ7QpkxsDp` (9/9 bulan hijau, 97.1% single-sided SOL)
- `FYSnx38wWouiXCYZQwuebWy8duUMHaMiSiWuYVyV3VWe` (3/3 bulan hijau, +\$26.3k)
- `6pmpBZfrvpZkjH6cFGnD9KAXYCMmppc8TeuUuoRrkaTn` (4/4 bulan hijau, wide defensive range)
- `LPTRpWGJWrnMqhFY9ajZMQjUaUjHP3iss2Tu6kxQXxB` (6/6 bulan hijau, 83% SOL winrate)
- `AQgwjnhAz3nEDVQhuRne6sacBhNsgeeGENryLWQpaJSf` & `2BWiH5bXGofoDBJD6n4MnNFUm3LhJceb52MPVzem1r1y` (scalper / dip-catcher)

## Cara Kerja Strategi (Single-Sided SOL Bid-Ask)
1. **Screening Pool Live (`meteora_api.py`)**: Memindai pool memecoin aktif via `https://dlmm.datapi.meteora.ag/pools` dengan filter ketat: `freeze_authority_disabled`, bukan blacklist, TVL \$15k–\$600k, `bin_step` 80–160 (sweet spot 100), `base_fee` ≥ 1%, volume 30m/1h aktif, dan `fee_tvl_ratio` 1h ≥ 0.25%.
2. **Entry Single-Sided SOL (`dlmm_math.py`)**: Deposit 100% SOL ke bin di bawah harga saat ini dengan distribusi **Bid-Ask** (bobot SOL lebih tebal di bin bawah sehingga rata-rata beli lebih murah saat dip, IL jauh lebih kecil saat crash, dan bebas risiko beli di pucuk).
3. **Simulasi Bin Diskret Realistis**: Menghitung perpindahan inventory SOL ↔ Memecoin per bin diskret, akumulasi fee hanya saat harga berada di dalam range, biaya tx Solana, dan slippage swap jika keluar masih membawa sisa memecoin.
4. **Manajemen Exit Disiplin (`bot.py`)**: Take-profit target, auto-redeploy saat harga naik melewati batas atas (100% balik ke SOL), cut-loss keras / OOR-below timer (anti pegang koin rug), dan fee-decay exit.

## Cara Menjalankan

### 1. Jalankan Paper Trading Live (Real-Time)
```bash
# Preset Sniper (rekomendasi, 70 bin Bid-Ask, modal simulasi 20 SOL, update tiap 30 detik)
python3 bot.py --strategy sniper --capital-sol 20 --interval 30

# Preset Swing (defensif lebar 130 bin)
python3 bot.py --strategy swing --capital-sol 20 --interval 60

# Preset Scalper (50 bin, fast rotation)
python3 bot.py --strategy scalper --capital-sol 20 --interval 20

# Cek status & histori trade tersimpan di SQLite
python3 bot.py --status

# Reset saldo paper trading
python3 bot.py --reset --strategy sniper --capital-sol 20
```

### 2. Jalankan Backtest pada Data OHLCV Real Meteora
```bash
python3 backtest.py --strategy all --timeframe 1h --pools 12
```
