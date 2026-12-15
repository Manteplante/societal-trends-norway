# Changelog

## [0.3.1](https://github.com/Manteplante/societal-trends-norway/compare/v0.3.0...v0.3.1) (2026-12-15)


### Bug Fixes

* clarify age groups and regions on Omsorgstjenester ([5436824](https://github.com/Manteplante/societal-trends-norway/commit/5436824c493a1fa6142d195587ba89226efc7255))

## [0.3.0](https://github.com/Manteplante/societal-trends-norway/compare/v0.2.0...v0.3.0) (2026-12-15)


### Features

* Norwegian app, new front image, clearer deployment guide ([8d0568c](https://github.com/Manteplante/societal-trends-norway/commit/8d0568c223f9f698b4b81626c4c3df76d858f596))

## [0.2.0](https://github.com/Manteplante/societal-trends-norway/compare/v0.1.0...v0.2.0) (2026-12-14)


### Features

* add nursing home, low income and social assistance pages ([bab3f8c](https://github.com/Manteplante/societal-trends-norway/commit/bab3f8c7b94f9b6e5f6acb6d0924931c517538ed))
* add population change and family type pages ([aff80ae](https://github.com/Manteplante/societal-trends-norway/commit/aff80aeab791112c3e92309c42413cfbfea4338e))
* **charts:** earthy palette tuned to the terracotta theme ([0b73f75](https://github.com/Manteplante/societal-trends-norway/commit/0b73f7574b43cf4bb91de7d45186bb9e34ffca7a))
* **db:** SQLite/Postgres warehouse layer with hashed upserts ([6937248](https://github.com/Manteplante/societal-trends-norway/commit/6937248f788817c15ad0de269b641dfbfd7fb26b))
* **home:** cite SSB, the ssb_statistikkbanken wrapper and pxwebpy ([3fe3109](https://github.com/Manteplante/societal-trends-norway/commit/3fe3109932a079640e92d04c894feb185fbe90dd))
* **ingest:** incremental SSB loads into raw_* tables; delivery built from raw ([51a99b4](https://github.com/Manteplante/societal-trends-norway/commit/51a99b48505ca83d8c22dd2f402eb1892e4ac9e8))
* installed ssb library and updated agents md ([c4877e1](https://github.com/Manteplante/societal-trends-norway/commit/c4877e1f56235072691adc26f34f29f011558020))
* make upload pushes local tables to the bucket ([5100b3a](https://github.com/Manteplante/societal-trends-norway/commit/5100b3ac221d1d8377498dd778f691409222a06a))
* **model:** star schema with region history between raw and the page tables ([a8906b1](https://github.com/Manteplante/societal-trends-norway/commit/a8906b14b7e85204589d174a94079ba5b3da263d))
* **storage:** read and write tables in Supabase Storage ([6c42ab0](https://github.com/Manteplante/societal-trends-norway/commit/6c42ab08794d828780fda6faeef765d999d1deb3))
* **storage:** read and write the SQLite warehouse; grouped make menu ([9f7ac92](https://github.com/Manteplante/societal-trends-norway/commit/9f7ac92c07e1fb48dcf0591a3aec8cff5d8d51da))
* **sync:** make push / pull / check-database between SQLite and Supabase Postgres ([15e4e93](https://github.com/Manteplante/societal-trends-norway/commit/15e4e93ff03a06ef418365d2154c532c2f49b565))
* **update:** completed end-to-end pipeline ([e060563](https://github.com/Manteplante/societal-trends-norway/commit/e0605634144cc0c248fa328939f0487840e9050a))
* updated project content ([f3e5b7b](https://github.com/Manteplante/societal-trends-norway/commit/f3e5b7bbac8a551fbd6791725aef7a37aafc171c))


### Bug Fixes

* **db:** no connect-timeout stalls on an unreachable Postgres; bashrc-first secrets ([a98afd0](https://github.com/Manteplante/societal-trends-norway/commit/a98afd0503cd7a9b6f841379b78e4118acf34e7f))
* **db:** refuse unsafe schema, table and column names before they reach SQL ([d8063ba](https://github.com/Manteplante/societal-trends-norway/commit/d8063bafc829487349de61c94a1fd75aa8e86234))
* **doctor:** flag [YOUR-DATABASE-PASSWORD] and &lt;…&gt; template placeholders in the URL ([a4ba540](https://github.com/Manteplante/societal-trends-norway/commit/a4ba540909c4de1ccd04665401c65f97ade8efaa))
* fixed the uv sync frozen ([114c668](https://github.com/Manteplante/societal-trends-norway/commit/114c668f92e13613d36af9c9c30ad7c47a6ebaeb))
* **pages:** drop CSV/parquet workarounds; docstrings name the delivery builder ([f4e9c95](https://github.com/Manteplante/societal-trends-norway/commit/f4e9c959f879ff170604764cad97a46c6f1b702b))
* retry SSB fetches on server errors in the ingest notebook ([5c1c39e](https://github.com/Manteplante/societal-trends-norway/commit/5c1c39e676b84a3e04d4d251d7917306012d64b1))
