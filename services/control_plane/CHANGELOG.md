# Changelog

## [1.6.10](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.9...control-plane-v1.6.10) (2027-01-01)


### Bug Fixes

* Keycloak login logo follows Appearance, bump Superset, Grafana, Lightdash, Keycloak and Loki ([#136](https://github.com/m7xlab/fast2.dev-platform/issues/136)) ([838782a](https://github.com/m7xlab/fast2.dev-platform/commit/838782a0c2964012bc0336bdb1c0e69b5e272f6f))

## [1.6.9](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.8...control-plane-v1.6.9) (2026-12-30)


### Bug Fixes

* **deps:** bump base images and bundled tools ([#132](https://github.com/m7xlab/fast2.dev-platform/issues/132)) ([ddc8dbb](https://github.com/m7xlab/fast2.dev-platform/commit/ddc8dbb977c7999558a0550665e81621da676c49))

## [1.6.8](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.7...control-plane-v1.6.8) (2026-12-28)


### Bug Fixes

* **object-storage:** RustFS back to 1.0.7; feat(control-plane): 24 h sync timeline in Data in motion ([#121](https://github.com/m7xlab/fast2.dev-platform/issues/121)) ([c97c544](https://github.com/m7xlab/fast2.dev-platform/commit/c97c5445227003948b5f8696fcf3236ec9e31b6d))

## [1.6.7](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.6...control-plane-v1.6.7) (2026-12-28)


### Bug Fixes

* **deps:** upgrade platform services to the latest upstream versions (1.7.6) ([#114](https://github.com/m7xlab/fast2.dev-platform/issues/114)) ([0f8eb4e](https://github.com/m7xlab/fast2.dev-platform/commit/0f8eb4efe2797bcdce46ddcf77ee9ba6abe760f9))

## [1.6.6](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.5...control-plane-v1.6.6) (2026-12-28)


### Bug Fixes

* **control-plane:** default MotherDuck production schema to the project name ([#108](https://github.com/m7xlab/fast2.dev-platform/issues/108)) ([7747dc6](https://github.com/m7xlab/fast2.dev-platform/commit/7747dc618678b488a1c09780b0a68eae4a4ec6d8))
* **control-plane:** run in-process dbt step batches one at a time ([#110](https://github.com/m7xlab/fast2.dev-platform/issues/110)) ([371c8eb](https://github.com/m7xlab/fast2.dev-platform/commit/371c8eb1e4dee64df4912dea4f0116a6601da80f))

## [1.6.5](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.4...control-plane-v1.6.5) (2026-12-24)


### Bug Fixes

* **control-plane:** read every cookie header and check scheme and empty host in the origin check ([#97](https://github.com/m7xlab/fast2.dev-platform/issues/97)) ([9d016ad](https://github.com/m7xlab/fast2.dev-platform/commit/9d016ade9e83c10dcf28b04c3e4a518bc33cfcf5))

## [1.6.4](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.3...control-plane-v1.6.4) (2026-12-23)


### Bug Fixes

* **control-plane:** refuse cross-site writes authenticated by the session cookie ([#95](https://github.com/m7xlab/fast2.dev-platform/issues/95)) ([0dc1dc5](https://github.com/m7xlab/fast2.dev-platform/commit/0dc1dc59245b865daaa0331ba422e48ccc033ccb))

## [1.6.3](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.2...control-plane-v1.6.3) (2026-12-23)


### Bug Fixes

* **control-plane:** block open redirect after sign-in and stop returning exception text ([#92](https://github.com/m7xlab/fast2.dev-platform/issues/92)) ([c1bcc55](https://github.com/m7xlab/fast2.dev-platform/commit/c1bcc5595fee4eb32c6273df1469ca9bc00a309c))

## [1.6.2](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.1...control-plane-v1.6.2) (2026-12-23)


### Bug Fixes

* **security:** close path traversal, XSS, YAML injection and secret exposure found by CodeQL ([#89](https://github.com/m7xlab/fast2.dev-platform/issues/89)) ([3ae6875](https://github.com/m7xlab/fast2.dev-platform/commit/3ae68754a638a6f27b692f6171487c1cc8860fde))

## [1.6.1](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.6.0...control-plane-v1.6.1) (2026-12-23)


### Bug Fixes

* **control-plane:** remove the hardcoded build version from the sign-in page ([#87](https://github.com/m7xlab/fast2.dev-platform/issues/87)) ([1d419d0](https://github.com/m7xlab/fast2.dev-platform/commit/1d419d0677b8cd4e3a787c7530d20ddd41200edb))

## [1.6.0](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.5.0...control-plane-v1.6.0) (2026-12-23)


### Features

* **control-plane:** show the platform version and available upgrades to administrators ([#84](https://github.com/m7xlab/fast2.dev-platform/issues/84)) ([24c32af](https://github.com/m7xlab/fast2.dev-platform/commit/24c32af1ad5c13d738083f9a39ea87aa2835301d))

## [1.5.0](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.4.0...control-plane-v1.5.0) (2026-12-16)


### Features

* **modeling:** keep IDE settings across restarts, follow the console theme ([#42](https://github.com/m7xlab/fast2.dev-platform/issues/42)) ([9eea566](https://github.com/m7xlab/fast2.dev-platform/commit/9eea56647ac2f6b65ca3bcce2007e5b18cbda2f4))

## [1.4.0](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.3.0...control-plane-v1.4.0) (2026-12-15)


### Features

* **monitoring:** alert on Airbyte jobs and DAG runs that run too long ([#39](https://github.com/m7xlab/fast2.dev-platform/issues/39)) ([2ee741b](https://github.com/m7xlab/fast2.dev-platform/commit/2ee741bc2aa137e6d9a30b4f27da4ac1b11cab62))

## [1.3.0](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.2.0...control-plane-v1.3.0) (2026-12-15)


### Features

* **f2dc:** agent tools for project context, viewer fills the page ([#38](https://github.com/m7xlab/fast2.dev-platform/issues/38)) ([c4914d8](https://github.com/m7xlab/fast2.dev-platform/commit/c4914d8106107f1c5924af7840f31049f2984215))

## [1.2.0](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.1.0...control-plane-v1.2.0) (2026-12-15)


### Features

* **f2dc:** ERD from all relationship sources, ERD switch, compact header, health check alignment ([#34](https://github.com/m7xlab/fast2.dev-platform/issues/34)) ([ec22f30](https://github.com/m7xlab/fast2.dev-platform/commit/ec22f307276549e8ed303bb97ede10a58c4c609f))

## [1.1.0](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.0.2...control-plane-v1.1.0) (2026-12-14)


### Features

* MotherDuck as a data warehouse ([#28](https://github.com/m7xlab/fast2.dev-platform/issues/28)) ([aa97b76](https://github.com/m7xlab/fast2.dev-platform/commit/aa97b76dc95bebcc4fe331c2c66db5c945484f41))


### Bug Fixes

* **streaming:** stream CDC into MotherDuck ([#33](https://github.com/m7xlab/fast2.dev-platform/issues/33)) ([7dbf928](https://github.com/m7xlab/fast2.dev-platform/commit/7dbf9281ab42584e591feaa1db13a0828bcd9c03))

## [1.0.2](https://github.com/m7xlab/fast2.dev-platform/compare/control-plane-v1.0.1...control-plane-v1.0.2) (2026-12-06)


### Bug Fixes

* **ci:** green CI and security checks, runner release job, Docker Hub overviews ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))
* **platform:** terragrunt 1.2.4 ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))
* **security:** clear dependency and image findings ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))
* **security:** override pinned certifi, uv and nested handlebars in images ([cd0afea](https://github.com/m7xlab/fast2.dev-platform/commit/cd0afead140288a5fabcd4cc32b5dd7cd3d3ecee))
