# Changelog

## [0.19.0](https://github.com/Niecke/tiny-crm/compare/v0.18.0...v0.19.0) (2027-01-02)


### Features

* **ai-research:** verify proposed contact data against the web before proposing ([#708](https://github.com/Niecke/tiny-crm/issues/708)) ([9b0c14b](https://github.com/Niecke/tiny-crm/commit/9b0c14bd82ed71f7a6467af2affb2d706ad31383))
* **contacts:** ask for the contact basis below the email and collapse rare fields ([#719](https://github.com/Niecke/tiny-crm/issues/719)) ([2194ac7](https://github.com/Niecke/tiny-crm/commit/2194ac7b73d7f3f1e7faac80fe919607369608a5))
* **deals:** link calls, notes and tasks logged on a deal to its contact and organization ([#713](https://github.com/Niecke/tiny-crm/issues/713)) ([ee0a0d9](https://github.com/Niecke/tiny-crm/commit/ee0a0d9d2af1b95575738f493323be83b6eb8d6e))
* **deals:** offer to complete a deal's open tasks when it is won or lost ([#718](https://github.com/Niecke/tiny-crm/issues/718)) ([fc46cb0](https://github.com/Niecke/tiny-crm/commit/fc46cb0965e5dd0d24e54da244d0cf057623c80b))
* **deals:** show value and expected close date in the phone deal list ([#716](https://github.com/Niecke/tiny-crm/issues/716)) ([0fda484](https://github.com/Niecke/tiny-crm/commit/0fda484d7c2249afa8068e43decefb25957a4ea5))
* **mail:** send mail to contacts through Gmail ([#720](https://github.com/Niecke/tiny-crm/issues/720)) ([548f3ac](https://github.com/Niecke/tiny-crm/commit/548f3ac0315910fb12bc0c20d72945813b38a87f))
* **numbers:** forecast by expected close month and value sums per board column ([#715](https://github.com/Niecke/tiny-crm/issues/715)) ([521bba3](https://github.com/Niecke/tiny-crm/commit/521bba3dfec4c52c2b0d0198bb84f7c7674a45f8))
* **organizations:** show deals, tasks and the contacts' interactions on the organization page ([#714](https://github.com/Niecke/tiny-crm/issues/714)) ([81c145a](https://github.com/Niecke/tiny-crm/commit/81c145a506013ea4bc845c8fcf4ed9247952c391))
* **tasks:** complete and snooze tasks from the dashboard and task list ([#717](https://github.com/Niecke/tiny-crm/issues/717)) ([77e3299](https://github.com/Niecke/tiny-crm/commit/77e3299b086bd46c1121653a4dad3adc60b16a85))


### Bug Fixes

* **mobile:** wrap the timeline filter and show today's tasks first on the phone dashboard ([#712](https://github.com/Niecke/tiny-crm/issues/712)) ([3fcae7e](https://github.com/Niecke/tiny-crm/commit/3fcae7e847341d7883cd2c83f31aa3bd6373eb82))
* **sequences:** read datetimes without a UTC offset as UTC instead of failing with 500 ([#721](https://github.com/Niecke/tiny-crm/issues/721)) ([6e7bc85](https://github.com/Niecke/tiny-crm/commit/6e7bc8587a035ac4c5ecefa0e6ec829534ebeaa7))

## [0.18.0](https://github.com/Niecke/tiny-crm/compare/v0.17.0...v0.18.0) (2026-12-30)


### Features

* **ai:** record AI requests with tokens and cost and show monthly usage ([#705](https://github.com/Niecke/tiny-crm/issues/705)) ([e5d4188](https://github.com/Niecke/tiny-crm/commit/e5d4188839bd04bef191e169ee02a0cf828a7c10))
* **mail:** AI evaluation of filed mails into approval proposals ([#702](https://github.com/Niecke/tiny-crm/issues/702)) ([33ffc62](https://github.com/Niecke/tiny-crm/commit/33ffc62087422c32f3825c075aa403db7b88b62f))
* **mail:** read Gmail via the Google login and replace Brevo inbound filing ([#698](https://github.com/Niecke/tiny-crm/issues/698)) ([d9871bd](https://github.com/Niecke/tiny-crm/commit/d9871bdf03d22eb6d0a1896ccbc59ffd4d741d3d))
* **notes:** replace the Inbox with simple note taking ([#688](https://github.com/Niecke/tiny-crm/issues/688)) ([14e17d3](https://github.com/Niecke/tiny-crm/commit/14e17d30f480a99dd4d6219fd4d942738a2564f8))
* **proposals:** let agents propose profiles ([#700](https://github.com/Niecke/tiny-crm/issues/700)) ([5bddad6](https://github.com/Niecke/tiny-crm/commit/5bddad6efd42a3ff016d01fb6f680df3415c0de3))
* **proposals:** let agents propose projects and link tasks to them ([#706](https://github.com/Niecke/tiny-crm/issues/706)) ([95df510](https://github.com/Niecke/tiny-crm/commit/95df5102ea1981a8299879bb47a6f4ce0ddfc50e))


### Bug Fixes

* **retention:** count do-not-contact organizations as outreach ([#687](https://github.com/Niecke/tiny-crm/issues/687)) ([46f7a9d](https://github.com/Niecke/tiny-crm/commit/46f7a9d65cfb805ccd60dc36c2b2b1cb81a765a7))

## [0.17.0](https://github.com/Niecke/tiny-crm/compare/v0.16.0...v0.17.0) (2026-12-28)


### Features

* **security:** add NetworkPolicies for backend, worker, Postgres and Redis ([#657](https://github.com/Niecke/tiny-crm/issues/657)) ([ecfe4bb](https://github.com/Niecke/tiny-crm/commit/ecfe4bb14771e99e3953a768d992a4a3cc793678))
* **security:** move the refresh token to an HttpOnly cookie ([#660](https://github.com/Niecke/tiny-crm/issues/660)) ([bb6ab5b](https://github.com/Niecke/tiny-crm/commit/bb6ab5b7d134ada28aa3fbc318eeb3aeec124776))
* show the state of every integration on the System page ([#666](https://github.com/Niecke/tiny-crm/issues/666)) ([5c73619](https://github.com/Niecke/tiny-crm/commit/5c7361943bb7507b03840c2a6b60c244a1f3c407))
* **ui:** command palette (Ctrl+K) for pages and records ([#667](https://github.com/Niecke/tiny-crm/issues/667)) ([1fcdcbf](https://github.com/Niecke/tiny-crm/commit/1fcdcbf491803c3c02accbc37a17200bb0fc91fc))
* **ui:** group the sidebar into collapsible sections ([#665](https://github.com/Niecke/tiny-crm/issues/665)) ([fe13857](https://github.com/Niecke/tiny-crm/commit/fe138575e659856216f3660a0ddb2e12da656754))


### Bug Fixes

* **chart:** keep the calendar feed secret out of Traefik's access log ([#659](https://github.com/Niecke/tiny-crm/issues/659)) ([cc930fb](https://github.com/Niecke/tiny-crm/commit/cc930fb66b567ab11e388c1177e4e250c93368c6))
* **deploy:** raise the backend memory limit to 512Mi ([#684](https://github.com/Niecke/tiny-crm/issues/684)) ([ac22db1](https://github.com/Niecke/tiny-crm/commit/ac22db11a38a6e0fb5d95511886a9605ca24c0fa))
* **documents:** answer 422 for malformed tags on upload ([#655](https://github.com/Niecke/tiny-crm/issues/655)) ([2e98301](https://github.com/Niecke/tiny-crm/commit/2e98301321c7e19bf8eedd40a6ac5d76573e8afd))
* **frontend:** patch Alpine packages in the image and accept Caddy binary findings for now ([#664](https://github.com/Niecke/tiny-crm/issues/664)) ([8ea5bad](https://github.com/Niecke/tiny-crm/commit/8ea5bad81a97416a69d93f1e0914ac542cef9de1))
* **integrations:** judge each integration by its own worker and current settings ([#685](https://github.com/Niecke/tiny-crm/issues/685)) ([1957fdb](https://github.com/Niecke/tiny-crm/commit/1957fdb082a23e5dcf36c3cbbc180c697939cd23))
* **security:** check the token before reading large bodies and send card photos as files ([#650](https://github.com/Niecke/tiny-crm/issues/650)) ([02e5dd2](https://github.com/Niecke/tiny-crm/commit/02e5dd2d87810f1731d56c1f1b1b1d13125a0fcf))
* **security:** limit page size and memory when rendering PDF previews ([#649](https://github.com/Niecke/tiny-crm/issues/649)) ([6828082](https://github.com/Niecke/tiny-crm/commit/68280824284b510a31b5418a0dac0458e6b366a1))
* **security:** log query parameter names without their values ([#652](https://github.com/Niecke/tiny-crm/issues/652)) ([5398bd3](https://github.com/Niecke/tiny-crm/commit/5398bd354d745d95f3eb2c117fc9702608b91afb))
* **security:** rate-limit business-card scans and imports per user ([#651](https://github.com/Niecke/tiny-crm/issues/651)) ([ed8ddfe](https://github.com/Niecke/tiny-crm/commit/ed8ddfe7eaa561136efeba4eb210829b400abdc4))
* **security:** research client connects to the address that was checked ([#658](https://github.com/Niecke/tiny-crm/issues/658)) ([735af42](https://github.com/Niecke/tiny-crm/commit/735af42d933da25561ab199ef9247e43ae31fcd0))
* **ui:** restyle the collapsible sidebar group headings ([#680](https://github.com/Niecke/tiny-crm/issues/680)) ([6e26cf3](https://github.com/Niecke/tiny-crm/commit/6e26cf3faa98b7984d57c7c60f72ee1d9814ddc6))
* **ui:** right-align the Export all data button on the Account page ([#673](https://github.com/Niecke/tiny-crm/issues/673)) ([2be9c30](https://github.com/Niecke/tiny-crm/commit/2be9c30b40a8942fd6559952d7718972fe5e40dc))

## [0.16.0](https://github.com/Niecke/tiny-crm/compare/v0.15.0...v0.16.0) (2026-12-24)


### Features

* file incoming mail from contacts forwarded by Gmail ([#613](https://github.com/Niecke/tiny-crm/issues/613)) ([c6f0a55](https://github.com/Niecke/tiny-crm/commit/c6f0a556d8bcfcec97d8c63e643a738db58c7fab))
* **gdpr:** review and approve deletion of outreach data 2 years after the last contact ([#614](https://github.com/Niecke/tiny-crm/issues/614)) ([f078399](https://github.com/Niecke/tiny-crm/commit/f07839979b505077e372a6c870f560ca4609847c))
* move rate limiting to Redis and limit API requests ([#609](https://github.com/Niecke/tiny-crm/issues/609)) ([28362dd](https://github.com/Niecke/tiny-crm/commit/28362dde17db53f9e1f9e7f0f48a37254f3ddda8))


### Bug Fixes

* **deps:** update docker.io/library/python:3.14-slim docker digest to 6d1ef73 ([#608](https://github.com/Niecke/tiny-crm/issues/608)) ([1d4a480](https://github.com/Niecke/tiny-crm/commit/1d4a480799eeb7ee578f4941dc3451b5d2063a5e))
* **paperless:** name the cause of 401 and 403 errors and pin the SHA-256 duplicate check ([#611](https://github.com/Niecke/tiny-crm/issues/611)) ([97c2732](https://github.com/Niecke/tiny-crm/commit/97c2732832cacaf51c4896d2b03fc901c41ffb3d))
* **security:** limit the request body size on every route ([#612](https://github.com/Niecke/tiny-crm/issues/612)) ([3b22859](https://github.com/Niecke/tiny-crm/commit/3b22859a4b0c93f7bbe927ed9296a58ccaa1760f))

## [0.15.0](https://github.com/Niecke/tiny-crm/compare/v0.14.0...v0.15.0) (2026-12-23)


### Features

* **chart:** spread replicas across nodes and add PodDisruptionBudgets ([#600](https://github.com/Niecke/tiny-crm/issues/600)) ([cc5715f](https://github.com/Niecke/tiny-crm/commit/cc5715fb06b01bc2b6c9a864c3b025a730b72365))
* crop business card photos and keep them as a document on the contact ([#589](https://github.com/Niecke/tiny-crm/issues/589)) ([8254636](https://github.com/Niecke/tiny-crm/commit/8254636caa49a6d9bdad8a0bb9e797dd693461d2))
* **documents:** hand over documents to Paperless-ngx ([#587](https://github.com/Niecke/tiny-crm/issues/587)) ([b51eab2](https://github.com/Niecke/tiny-crm/commit/b51eab269ef2f44d05c62e6f035feb87ee4fd5aa))
* read business card scans in the background worker ([#588](https://github.com/Niecke/tiny-crm/issues/588)) ([d1ccc8b](https://github.com/Niecke/tiny-crm/commit/d1ccc8bcea47662b7677a06d8b393c5d195835b4))
* research contacts and organizations with your own LLM ([#590](https://github.com/Niecke/tiny-crm/issues/590)) ([d0bfc75](https://github.com/Niecke/tiny-crm/commit/d0bfc75eb0c583e9cff3fb41655a54bffac63040))

## [0.14.0](https://github.com/Niecke/tiny-crm/compare/v0.13.0...v0.14.0) (2026-12-22)


### Features

* **chart:** run all pods with dedicated service accounts and no API token ([#585](https://github.com/Niecke/tiny-crm/issues/585)) ([f53b3b7](https://github.com/Niecke/tiny-crm/commit/f53b3b743874152cd18a95b3115c129938a653dd))
* complete the dashboard numbers with lost reasons, sources, replies and delivery ([#584](https://github.com/Niecke/tiny-crm/issues/584)) ([39ec598](https://github.com/Niecke/tiny-crm/commit/39ec5985d6e35006e29cc68ea44ff86b45b0e1a0))
* file an email by BCC to a private inbox address ([#583](https://github.com/Niecke/tiny-crm/issues/583)) ([438b0db](https://github.com/Niecke/tiny-crm/commit/438b0db113f0fb8f87c7828101d6ec56a2860fa0))
* **letters:** add the Art. 14 GDPR privacy notice to letter PDFs ([#592](https://github.com/Niecke/tiny-crm/issues/592)) ([ea63127](https://github.com/Niecke/tiny-crm/commit/ea63127fb53bded747fe9f3ba375e02c2b796165))
* **letters:** keep the letter sender in company settings and per-user data ([#594](https://github.com/Niecke/tiny-crm/issues/594)) ([4cfd720](https://github.com/Niecke/tiny-crm/commit/4cfd720d491a5061b826f3c375ffdde4ed87e153))
* log an email as an interaction from a contact ([#577](https://github.com/Niecke/tiny-crm/issues/577)) ([b440a2d](https://github.com/Niecke/tiny-crm/commit/b440a2d1cab8ba1392739d469666bcafca270748))


### Bug Fixes

* **leads:** make name and e-mail redaction linear in the input ([#586](https://github.com/Niecke/tiny-crm/issues/586)) ([2b0ba9a](https://github.com/Niecke/tiny-crm/commit/2b0ba9aaec9ef4fa4317416e62b88e0c4b624a95))
* throttle password change and require the password to enable MFA ([#595](https://github.com/Niecke/tiny-crm/issues/595)) ([93f3a55](https://github.com/Niecke/tiny-crm/commit/93f3a5527defbe705699b0fdd191ca08ff292801))

## [0.13.0](https://github.com/Niecke/tiny-crm/compare/v0.12.0...v0.13.0) (2026-12-22)


### Features

* **deals:** download a letter as PDF ([#573](https://github.com/Niecke/tiny-crm/issues/573)) ([1a6cfff](https://github.com/Niecke/tiny-crm/commit/1a6cfff712bd32485757798d86ffa81af837f47f))
* keep-in-touch reminders and a reactivation list ([#574](https://github.com/Niecke/tiny-crm/issues/574)) ([68ef186](https://github.com/Niecke/tiny-crm/commit/68ef186d28222059b91f8e3a658e3a6f65b48fcf))
* **leads:** link leads to their existing organization and deal ([#571](https://github.com/Niecke/tiny-crm/issues/571)) ([a1e799b](https://github.com/Niecke/tiny-crm/commit/a1e799bad71a333e3f2276835534ffa0d231e47c))
* outreach sequences with automatic next steps ([#575](https://github.com/Niecke/tiny-crm/issues/575)) ([6790b22](https://github.com/Niecke/tiny-crm/commit/6790b225b558a66ee3050e556f4555b42aa5c79d))

## [0.12.0](https://github.com/Niecke/tiny-crm/compare/v0.11.0...v0.12.0) (2026-12-20)


### Features

* **deals:** letter editor with import of sent letters ([#563](https://github.com/Niecke/tiny-crm/issues/563)) ([3e618e6](https://github.com/Niecke/tiny-crm/commit/3e618e6c7f0bcfd4908484580facdb5f40fd5ea3))
* **deploy:** pin the Postgres image and verify CloudNativePG signatures ([#559](https://github.com/Niecke/tiny-crm/issues/559)) ([afdc1ab](https://github.com/Niecke/tiny-crm/commit/afdc1ab6fff9b568c66ff10e6e4676d0bd38df0c)), refs [#502](https://github.com/Niecke/tiny-crm/issues/502)
* **security:** generate a CrowdSec AppSec allowlist from the OpenAPI spec ([#561](https://github.com/Niecke/tiny-crm/issues/561)) ([c4b1fb1](https://github.com/Niecke/tiny-crm/commit/c4b1fb101e72a140eb4182411ac329ecd0254144))

## [0.11.0](https://github.com/Niecke/tiny-crm/compare/v0.10.0...v0.11.0) (2026-12-20)


### Features

* briefing by mail and a weekly outreach digest ([#557](https://github.com/Niecke/tiny-crm/issues/557)) ([968d115](https://github.com/Niecke/tiny-crm/commit/968d115cc4ff3b92ebe1cba44f3b3a0e633d343c))
* **deploy:** verify cosign image signatures with a Kyverno policy ([#503](https://github.com/Niecke/tiny-crm/issues/503)) ([92afb44](https://github.com/Niecke/tiny-crm/commit/92afb449110a6a429ac4afbb376a347d66c7dee1))
* lead objections, retention job and GDPR records ([#555](https://github.com/Niecke/tiny-crm/issues/555)) ([64a0644](https://github.com/Niecke/tiny-crm/commit/64a064451d3ef83625876dde1c9f266c3ecb7b50))
* **leads:** add leads dashboard with promote action ([#554](https://github.com/Niecke/tiny-crm/issues/554)) ([999c2cf](https://github.com/Niecke/tiny-crm/commit/999c2cf0b0223692f380a7a7928e01f9f5439d32))
* **leads:** let agents propose lead candidates for approval ([#562](https://github.com/Niecke/tiny-crm/issues/562)) ([d087ab7](https://github.com/Niecke/tiny-crm/commit/d087ab77d882f7e6017d8e367e5afd5b45af5f8d))


### Bug Fixes

* **worker:** wait for the schema instead of crash-looping so a fresh chart install completes ([#556](https://github.com/Niecke/tiny-crm/issues/556)) ([c540a76](https://github.com/Niecke/tiny-crm/commit/c540a76060d098d64f80b87cde16ef86a4d13c5b))

## [0.10.0](https://github.com/Niecke/tiny-crm/compare/v0.9.0...v0.10.0) (2026-12-20)


### Features

* agent proposals reserve entity ids so dependent proposals can chain ([#540](https://github.com/Niecke/tiny-crm/issues/540)) ([e4690da](https://github.com/Niecke/tiny-crm/commit/e4690da73aa29029e744339be12e76444faf5985))
* import the existing lead database into lead candidates ([#546](https://github.com/Niecke/tiny-crm/issues/546)) ([f68877b](https://github.com/Niecke/tiny-crm/commit/f68877b52f9acf2d1011f2371c8f9e6567dffac1))
* lead candidate data model with block list and read API ([#538](https://github.com/Niecke/tiny-crm/issues/538)) ([18b102f](https://github.com/Niecke/tiny-crm/commit/18b102fb6a871484de47bd6789ef9ce5f1ec4151))


### Bug Fixes

* **deps:** update docker.io/library/python:3.14-slim docker digest to f184ac0 ([#542](https://github.com/Niecke/tiny-crm/issues/542)) ([aacccb9](https://github.com/Niecke/tiny-crm/commit/aacccb999c5b0557d7e8dffcd531ec56c451fc89))

## [0.9.0](https://github.com/Niecke/tiny-crm/compare/v0.8.0...v0.9.0) (2026-12-17)


### Features

* **deploy:** run admin CLI commands in a one-off pod via deploy/admin-cli.sh ([#512](https://github.com/Niecke/tiny-crm/issues/512)) ([a2ced0b](https://github.com/Niecke/tiny-crm/commit/a2ced0badb69b9fbea93a2c9b6eba067e48ce02e))
* show open tasks on contact, organization and deal in the agent API ([#522](https://github.com/Niecke/tiny-crm/issues/522)) ([e7979a7](https://github.com/Niecke/tiny-crm/commit/e7979a7e9d84db1e73dd637637442caed5c64c4a))
* worker and job status on the System page ([#504](https://github.com/Niecke/tiny-crm/issues/504)) ([740466c](https://github.com/Niecke/tiny-crm/commit/740466c2ddb62d4d961ae7a0e41ffd294d63c946))


### Bug Fixes

* **deps:** update docker.io/library/python:3.14-slim docker digest to 03d49e0 ([#513](https://github.com/Niecke/tiny-crm/issues/513)) ([b927d20](https://github.com/Niecke/tiny-crm/commit/b927d20563a8745f5ecd848614ad56d57be863b4))
* **deps:** update docker.io/library/python:3.14-slim docker digest to 3825212 ([#498](https://github.com/Niecke/tiny-crm/issues/498)) ([fc74713](https://github.com/Niecke/tiny-crm/commit/fc747134254581708e056ee050d04aa05044154a))
* **deps:** update docker.io/rclone/rclone docker tag to v1.76.1 ([#518](https://github.com/Niecke/tiny-crm/issues/518)) ([4030da5](https://github.com/Niecke/tiny-crm/commit/4030da5e01b5b73d1e3d7d231088ecf78c363d77))
* **deps:** update node.js to deb5d66 ([#525](https://github.com/Niecke/tiny-crm/issues/525)) ([243a68e](https://github.com/Niecke/tiny-crm/commit/243a68e138d74a5e7536ecb953a60d5ecd447998))
* **deps:** update node.js to v24.24.0 ([#519](https://github.com/Niecke/tiny-crm/issues/519)) ([595ca22](https://github.com/Niecke/tiny-crm/commit/595ca225d865051aed8a0b80dc9344d9e29fa0b9))

## [0.8.0](https://github.com/Niecke/tiny-crm/compare/v0.7.0...v0.8.0) (2026-12-08)


### Features

* add profiles & listings module with recurring review tasks ([#464](https://github.com/Niecke/tiny-crm/issues/464)) ([c0d0bd3](https://github.com/Niecke/tiny-crm/commit/c0d0bd3309a8fbe001f7eff895d33bbbe0f49c7a))
* calendar view and private .ics feed for interactions ([#470](https://github.com/Niecke/tiny-crm/issues/470)) ([f839227](https://github.com/Niecke/tiny-crm/commit/f839227d0c8ca57be03c764c456c45328cb81d82))
* link a project to the deal that paid for it ([#472](https://github.com/Niecke/tiny-crm/issues/472)) ([86dc4aa](https://github.com/Niecke/tiny-crm/commit/86dc4aa2abe3ca27c4834cff8c1503549a43a01a))
* record direction on interactions ([#471](https://github.com/Niecke/tiny-crm/issues/471)) ([b27a2c0](https://github.com/Niecke/tiny-crm/commit/b27a2c0c117d4463d3d870e9d89047cdb5ebc5df))
* record first-contact basis and gate email links (T36) ([#467](https://github.com/Niecke/tiny-crm/issues/467)) ([9cb1f4d](https://github.com/Niecke/tiny-crm/commit/9cb1f4d4c42f90dc6ee87a7e9645d6eb1be7ce2b))
* **ui:** optional new look and feel, switchable per user in account settings ([#474](https://github.com/Niecke/tiny-crm/issues/474)) ([3315f9b](https://github.com/Niecke/tiny-crm/commit/3315f9b0c05170bfbfac2fe5f5412e6f7f704bb8))


### Bug Fixes

* **db:** duplicate Alembic revision d0e1f2a3b4c5 after [#467](https://github.com/Niecke/tiny-crm/issues/467)/[#469](https://github.com/Niecke/tiny-crm/issues/469) merge ([#490](https://github.com/Niecke/tiny-crm/issues/490)) ([e0e48d4](https://github.com/Niecke/tiny-crm/commit/e0e48d4b81380ae33a46e1798a42ef6b12d7e894)), closes [#489](https://github.com/Niecke/tiny-crm/issues/489)
* **db:** rechain link-projects-to-deals migration after interaction direction ([#483](https://github.com/Niecke/tiny-crm/issues/483)) ([#484](https://github.com/Niecke/tiny-crm/issues/484)) ([129096f](https://github.com/Niecke/tiny-crm/commit/129096fa057816516071d37057b6fe6484432b5d))

## [0.7.0](https://github.com/Niecke/tiny-crm/compare/v0.6.0...v0.7.0) (2026-12-05)


### Features

* auto-schedule follow-up tasks for outbound letters and emails ([#480](https://github.com/Niecke/tiny-crm/issues/480)) ([59e262e](https://github.com/Niecke/tiny-crm/commit/59e262e457b0d367744b370fdafaa1e5899ac11f))
* **deploy:** add Talos entry points for staging and production ([#459](https://github.com/Niecke/tiny-crm/issues/459)) ([90d9dbe](https://github.com/Niecke/tiny-crm/commit/90d9dbe507093ae6b33fca172e9bcd25021e3408))
* filter lists by tag and sort tasks and contacts ([#473](https://github.com/Niecke/tiny-crm/issues/473)) ([3fd89b7](https://github.com/Niecke/tiny-crm/commit/3fd89b7cf08e9d274f026e7f45909228b72f4f7b))
* GDPR export, full document erasure and documented retention ([#479](https://github.com/Niecke/tiny-crm/issues/479)) ([afe70c8](https://github.com/Niecke/tiny-crm/commit/afe70c82f5adc7ad827be0083c63ecf8052a8ba9))
* index the contact filter columns and tasks by contact ([#476](https://github.com/Niecke/tiny-crm/issues/476)) ([09929e8](https://github.com/Niecke/tiny-crm/commit/09929e871f4fa70b9e27885c4d3e0e1420db9725))
* lost categories, revisit dates and source on deals ([#465](https://github.com/Niecke/tiny-crm/issues/465)) ([3950613](https://github.com/Niecke/tiny-crm/commit/39506138a5841d789249cad1d2638271b88e4e71))
* per-stage probability defaults and weighted pipeline ([#466](https://github.com/Niecke/tiny-crm/issues/466)) ([f042667](https://github.com/Niecke/tiny-crm/commit/f042667575cdd14fdd6a7895083cc276ee43bef6))
* warn about duplicate contacts and merge them ([#141](https://github.com/Niecke/tiny-crm/issues/141)) ([#477](https://github.com/Niecke/tiny-crm/issues/477)) ([dd76147](https://github.com/Niecke/tiny-crm/commit/dd761478ede2c918cb6b8093c9d86a28a9a3e2f3))


### Bug Fixes

* **ci:** validate and pass promote source_tag input via env ([#478](https://github.com/Niecke/tiny-crm/issues/478)) ([16bd8bd](https://github.com/Niecke/tiny-crm/commit/16bd8bd7bfa7073ff54bf9a6459ef2b10d1e7efc))
* **deps:** update node.js to c20202e ([#468](https://github.com/Niecke/tiny-crm/issues/468)) ([e4c9e24](https://github.com/Niecke/tiny-crm/commit/e4c9e2426be5bea0cc03d7cab371ccce808d0acb))

## [0.6.0](https://github.com/Niecke/tiny-crm/compare/v0.5.1...v0.6.0) (2026-12-03)


### Features

* expose deal links in the agent API and add GET /v1/agent/deals/{id} ([#418](https://github.com/Niecke/tiny-crm/issues/418)) ([c5f3d40](https://github.com/Niecke/tiny-crm/commit/c5f3d405813298eb07cea9a611a7e15fe4eb16c1))
* reject unknown and unlinked agent proposal payloads, add unlinked interaction filter ([#446](https://github.com/Niecke/tiny-crm/issues/446)) ([8fac632](https://github.com/Niecke/tiny-crm/commit/8fac63211eadc969d1ba957da60f5a98a6dd1e85))
* two-way contact sync with Google Contacts ([#442](https://github.com/Niecke/tiny-crm/issues/442)) ([be9ecbe](https://github.com/Niecke/tiny-crm/commit/be9ecbea50c4deb5671add95ccb375f3eded1cb8))


### Bug Fixes

* **deps:** update docker.io/library/python:3.14-slim docker digest to f57c4c2 ([#420](https://github.com/Niecke/tiny-crm/issues/420)) ([9881589](https://github.com/Niecke/tiny-crm/commit/9881589d3a8199c1ebfadd156c4f062cadd30fd4))
* **deps:** update docker.io/rclone/rclone docker tag to v1.76.0 ([#440](https://github.com/Niecke/tiny-crm/issues/440)) ([2777030](https://github.com/Niecke/tiny-crm/commit/277703008f522c0fb60aac58ee9ee0de078df795))
* **deps:** update node.js to v24.23.0 ([#441](https://github.com/Niecke/tiny-crm/issues/441)) ([4e2f087](https://github.com/Niecke/tiny-crm/commit/4e2f08760099db0361d337fabb2be442ddb0ed2f))
* **deps:** update procrastinate to 3.12.0 ([#445](https://github.com/Niecke/tiny-crm/issues/445)) ([a3416c8](https://github.com/Niecke/tiny-crm/commit/a3416c81adfc66f37f62b01663666158eaa063f7))
* increase renovate prHourlyLimit ([#447](https://github.com/Niecke/tiny-crm/issues/447)) ([6515f5e](https://github.com/Niecke/tiny-crm/commit/6515f5e8a2723c7b0b82b3e465e5ec0c03321348))

## [0.5.1](https://github.com/Niecke/tiny-crm/compare/v0.5.0...v0.5.1) (2026-11-22)


### Bug Fixes

* keep field names on one line in the approvals diff and widen the page ([#412](https://github.com/Niecke/tiny-crm/issues/412)) ([8b9cad6](https://github.com/Niecke/tiny-crm/commit/8b9cad645db26076814b786f0d75262e7a9cb0ab))

## [0.5.0](https://github.com/Niecke/tiny-crm/compare/v0.4.0...v0.5.0) (2026-11-21)


### Features

* agent API tokens, read-only agent endpoints and MCP server ([#375](https://github.com/Niecke/tiny-crm/issues/375)) ([d069cb3](https://github.com/Niecke/tiny-crm/commit/d069cb3e9c9b38f27f5f9686556d3b319bc1e75a))
* agent proposals with an approvals inbox and MCP propose tools ([#393](https://github.com/Niecke/tiny-crm/issues/393)) ([f2af191](https://github.com/Niecke/tiny-crm/commit/f2af191560f10bc78f70375d38bfe42e6a787891))
* two-column record pages on wide screens with a dedicated notes panel ([#402](https://github.com/Niecke/tiny-crm/issues/402)) ([a8b41a1](https://github.com/Niecke/tiny-crm/commit/a8b41a1366745927396d40a065bfb36896fd9650))


### Bug Fixes

* **deps:** update caddy:alpine docker digest to 003a978 ([#388](https://github.com/Niecke/tiny-crm/issues/388)) ([a2b0752](https://github.com/Niecke/tiny-crm/commit/a2b0752be638489570917d258b43cac054a03722))
* **deps:** update caddy:alpine docker digest to 78bd350 ([#374](https://github.com/Niecke/tiny-crm/issues/374)) ([caaf051](https://github.com/Niecke/tiny-crm/commit/caaf05181233c4fc3932ccd830596936c6d0f7c8))
* **deps:** update docker.io/library/python:3.14-slim docker digest to 9aaa474 ([#373](https://github.com/Niecke/tiny-crm/issues/373)) ([42097a7](https://github.com/Niecke/tiny-crm/commit/42097a7c880dbf7619e65183f12e65278039264e))
* **deps:** update ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie docker digest to 48a0038 ([#383](https://github.com/Niecke/tiny-crm/issues/383)) ([a6592be](https://github.com/Niecke/tiny-crm/commit/a6592be4d74cd46d4139ed502134b38e7c258ac9))
* **deps:** update node.js to v24.22.3 ([#400](https://github.com/Niecke/tiny-crm/issues/400)) ([72bf1d8](https://github.com/Niecke/tiny-crm/commit/72bf1d8ecf1248397624627908e87d0a97cc975b))

## [0.4.0](https://github.com/Niecke/tiny-crm/compare/v0.3.0...v0.4.0) (2026-10-25)


### Features

* change access logs ([#334](https://github.com/Niecke/tiny-crm/issues/334)) ([58caca2](https://github.com/Niecke/tiny-crm/commit/58caca28b4b5e27aab7b4b8283c3a4617645a083))
* compact monthly calendar view on dashboard for logged and planned interactions ([#343](https://github.com/Niecke/tiny-crm/issues/343)) ([3e98573](https://github.com/Niecke/tiny-crm/commit/3e98573391d2eb634d6f8f7fa6b4b8156b402db9))
* import deals from lead_generation and vCard in/out ([#127](https://github.com/Niecke/tiny-crm/issues/127)) ([#302](https://github.com/Niecke/tiny-crm/issues/302)) ([765d660](https://github.com/Niecke/tiny-crm/commit/765d660f6d316e41113295a9a768f82e6bfaa8b4))
* show existing tags in dropdown when editing tags ([#290](https://github.com/Niecke/tiny-crm/issues/290)) ([#342](https://github.com/Niecke/tiny-crm/issues/342)) ([b72bc6a](https://github.com/Niecke/tiny-crm/commit/b72bc6a8efab44c7ae11dbd77ee81c6404c539b2))
* unified timeline on contact detail ([#130](https://github.com/Niecke/tiny-crm/issues/130)) ([#310](https://github.com/Niecke/tiny-crm/issues/310)) ([182a8f8](https://github.com/Niecke/tiny-crm/commit/182a8f8c5856c7e1d64e62a96cd53fd01c8c5f49))
* widen search in contacts, deals, and tasks to match linked records ([#348](https://github.com/Niecke/tiny-crm/issues/348)) ([5ddca7c](https://github.com/Niecke/tiny-crm/commit/5ddca7c70ed6eb3165c794fb19e5c26a4bc18463))


### Bug Fixes

* **deps:** update caddy:alpine docker digest to eb4d35b ([#351](https://github.com/Niecke/tiny-crm/issues/351)) ([52a1be3](https://github.com/Niecke/tiny-crm/commit/52a1be3a870d77e7ce481ba6d8c82bcb9de76982))
* **deps:** update docker.io/library/python:3.14-slim docker digest to 35caba8 ([#352](https://github.com/Niecke/tiny-crm/issues/352)) ([c1955c3](https://github.com/Niecke/tiny-crm/commit/c1955c3305b653215cf689bc5e0fc40ab7a9abed))
* **deps:** update docker.io/library/python:3.14-slim docker digest to a2b82f3 ([#283](https://github.com/Niecke/tiny-crm/issues/283)) ([5082eb2](https://github.com/Niecke/tiny-crm/commit/5082eb29af39ace1008a2942b78809ad06efb920))
* **deps:** update docker.io/library/python:3.14-slim docker digest to fbecd46 ([#346](https://github.com/Niecke/tiny-crm/issues/346)) ([641014c](https://github.com/Niecke/tiny-crm/commit/641014c069c32eb0da6ea6dc71759612e6d1395c))
* **deps:** update docker.io/rclone/rclone docker tag to v1.75.2 ([#292](https://github.com/Niecke/tiny-crm/issues/292)) ([bcea86e](https://github.com/Niecke/tiny-crm/commit/bcea86e981c8ae522d834186fc94a23ae7708d7f))
* **deps:** update ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie docker digest to 5efb669 ([#308](https://github.com/Niecke/tiny-crm/issues/308)) ([4761c4b](https://github.com/Niecke/tiny-crm/commit/4761c4bc9dd3576102a21f80083a4014bce7a2b6))
* **deps:** update ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie docker digest to f7e0013 ([#339](https://github.com/Niecke/tiny-crm/issues/339)) ([14a20ad](https://github.com/Niecke/tiny-crm/commit/14a20ad8a05b3b97fc37df357f5a421946a7c6cd))
* **deps:** update node.js to v24.22.0 ([#326](https://github.com/Niecke/tiny-crm/issues/326)) ([6432004](https://github.com/Niecke/tiny-crm/commit/643200452c1d5cac3a0f1ddd5c291e96d1c57f8d))
* **deps:** update node.js to v24.22.1 ([#362](https://github.com/Niecke/tiny-crm/issues/362)) ([4afc908](https://github.com/Niecke/tiny-crm/commit/4afc90860c3d616357ee95b8c954ed098a65961a))
* drop cap_net_bind_service file capability from frontend caddy binary ([#367](https://github.com/Niecke/tiny-crm/issues/367)) ([25d98a1](https://github.com/Niecke/tiny-crm/commit/25d98a179015d4d5a9a877395a585b0ca60f3107)), closes [#366](https://github.com/Niecke/tiny-crm/issues/366)
* **infra:** run backend and frontend containers as non-root ([#298](https://github.com/Niecke/tiny-crm/issues/298)) ([2258d5e](https://github.com/Niecke/tiny-crm/commit/2258d5e00d3dccf7002c8ae186572e5791bbfc97)), closes [#154](https://github.com/Niecke/tiny-crm/issues/154)
* picker sometimes not showing correct labels ([#317](https://github.com/Niecke/tiny-crm/issues/317)) ([f8437c4](https://github.com/Niecke/tiny-crm/commit/f8437c4ccb7e66565867feb875b513835226ece3))

## [0.3.0](https://github.com/Niecke/tiny-crm/compare/v0.2.0...v0.3.0) (2026-10-10)


### Features

* add two-factor sign-in with TOTP authenticator apps ([#274](https://github.com/Niecke/tiny-crm/issues/274)) ([245784d](https://github.com/Niecke/tiny-crm/commit/245784d493ba76ce99a6d0bbede4a6fa8a1eb5c8))
* add worker with procrastinate ([#288](https://github.com/Niecke/tiny-crm/issues/288)) ([41bacaa](https://github.com/Niecke/tiny-crm/commit/41bacaa65eb9b10ecb42fc55f946142ee1c9f189))
* business card scanner ([#276](https://github.com/Niecke/tiny-crm/issues/276)) ([0a24784](https://github.com/Niecke/tiny-crm/commit/0a24784cca99980ca76a270a0aefb346ddbe5917))
* log access requests as separate JSON fields ([#281](https://github.com/Niecke/tiny-crm/issues/281)) ([bc27a62](https://github.com/Niecke/tiny-crm/commit/bc27a623091f86d19b9cc64d6eb1644693c03b88))


### Bug Fixes

* align the Scan card button and log every failed card read ([#279](https://github.com/Niecke/tiny-crm/issues/279)) ([d76a2d9](https://github.com/Niecke/tiny-crm/commit/d76a2d929ac996801c29af355991007f85356611))
* **documents:** sanitize control characters in Content-Disposition header ([#291](https://github.com/Niecke/tiny-crm/issues/291)) ([5fa8856](https://github.com/Niecke/tiny-crm/commit/5fa88568f0c7fc37b2d222c0261d6b83b2ff31f1)), closes [#157](https://github.com/Niecke/tiny-crm/issues/157)
* let the scan create a company the card reader did not recognise ([#284](https://github.com/Niecke/tiny-crm/issues/284)) ([7f67e28](https://github.com/Niecke/tiny-crm/commit/7f67e28f45968c3bd402b1d69aed8997a11328cd))
* mark every business card field required so the schema is accepted ([#282](https://github.com/Niecke/tiny-crm/issues/282)) ([c26c0fb](https://github.com/Niecke/tiny-crm/commit/c26c0fb8ba4d3003f93d937fd116b09aaad98ed8))

## [0.2.0](https://github.com/Niecke/tiny-crm/compare/v0.1.0...v0.2.0) (2026-10-08)


### Features

* add a draft stage before lead in the deal pipeline ([#265](https://github.com/Niecke/tiny-crm/issues/265)) ([2cabae5](https://github.com/Niecke/tiny-crm/commit/2cabae5a70a24b29c0b0b3cd3b6b4655b5035b06))
* add app-wide search across all tables ([#243](https://github.com/Niecke/tiny-crm/issues/243)) ([d2197eb](https://github.com/Niecke/tiny-crm/commit/d2197ebfa4081dcc04f011b85e4d32156d31ef1d))
* add change history and optimistic concurrency control ([#142](https://github.com/Niecke/tiny-crm/issues/142)) ([#268](https://github.com/Niecke/tiny-crm/issues/268)) ([d93492d](https://github.com/Niecke/tiny-crm/commit/d93492d2acfbd422c74abc4f0d2554cb72b86db0))
* add Content-Security-Policy and security headers ([#235](https://github.com/Niecke/tiny-crm/issues/235)) ([833d375](https://github.com/Niecke/tiny-crm/commit/833d3759d9ca52d2e3cc255d5c5b90308627fcb5))
* add GET /metrics/dashboard with phase 0 and phase 1 numbers ([#138](https://github.com/Niecke/tiny-crm/issues/138)) ([#249](https://github.com/Niecke/tiny-crm/issues/249)) ([5aa993d](https://github.com/Niecke/tiny-crm/commit/5aa993d62f26cc50bf8c238250f8f731dca6c04c))
* add per-account login backoff and reset-mail cooldown ([#246](https://github.com/Niecke/tiny-crm/issues/246)) ([bc03a90](https://github.com/Niecke/tiny-crm/commit/bc03a90a1e7a34d36bc99cb5374e94be50f56c23))
* add won/lost outcomes and tasks completed to the dashboard numbers ([#138](https://github.com/Niecke/tiny-crm/issues/138)) ([#272](https://github.com/Niecke/tiny-crm/issues/272)) ([b691211](https://github.com/Niecke/tiny-crm/commit/b6912118d22665b1601875dfcae9143a2689b298))
* archive instead of delete ([#140](https://github.com/Niecke/tiny-crm/issues/140)) ([#258](https://github.com/Niecke/tiny-crm/issues/258)) ([4739353](https://github.com/Niecke/tiny-crm/commit/4739353f0ccc859803fa31131ca91392536932f1))
* fix release.yml ([#233](https://github.com/Niecke/tiny-crm/issues/233)) ([a3bd300](https://github.com/Niecke/tiny-crm/commit/a3bd30017d976919cd72497eda06b5ee71bdeaf7)), closes [#114](https://github.com/Niecke/tiny-crm/issues/114)
* **frontend:** show the number of due tasks in the nav ([#260](https://github.com/Niecke/tiny-crm/issues/260)) ([e6f87bb](https://github.com/Niecke/tiny-crm/commit/e6f87bb2839bd1693697e4ba6463754966935515))
* headline numbers and new deals per week on the dashboard ([#138](https://github.com/Niecke/tiny-crm/issues/138)) ([#261](https://github.com/Niecke/tiny-crm/issues/261)) ([202bed9](https://github.com/Niecke/tiny-crm/commit/202bed990852ef10e177ba7a7b8bcf9c192e1cdd))
* list deals past their expected close date in the morning briefing ([#117](https://github.com/Niecke/tiny-crm/issues/117)) ([#267](https://github.com/Niecke/tiny-crm/issues/267)) ([6a368f8](https://github.com/Niecke/tiny-crm/commit/6a368f83fe45b6cf0117d8c3c95bcfe57a8450ce))


### Bug Fixes

* **deps:** update caddy:alpine docker digest to 881bbc6 ([#231](https://github.com/Niecke/tiny-crm/issues/231)) ([81f0f82](https://github.com/Niecke/tiny-crm/commit/81f0f8237461fbdf616e0d8bbe59875d7db847da))
* **deps:** update caddy:alpine docker digest to d44355d ([#242](https://github.com/Niecke/tiny-crm/issues/242)) ([7392984](https://github.com/Niecke/tiny-crm/commit/73929846575139c369253bf02359351301736b04))
* **deps:** update caddy:alpine docker digest to d8542f4 ([#251](https://github.com/Niecke/tiny-crm/issues/251)) ([f5eccd1](https://github.com/Niecke/tiny-crm/commit/f5eccd15e78dbcdf7ef9f55ddbd89b2a714dd62d))
* **deps:** update docker.io/library/python:3.14-slim docker digest to c3e521d ([#227](https://github.com/Niecke/tiny-crm/issues/227)) ([fba9240](https://github.com/Niecke/tiny-crm/commit/fba924062768449b6ae2921b44a4fd8557a35b7c))
* **deps:** update docker.io/library/python:3.14-slim docker digest to f85c569 ([#252](https://github.com/Niecke/tiny-crm/issues/252)) ([a532a75](https://github.com/Niecke/tiny-crm/commit/a532a75b4da2630c1a51b55b026b42013f55edf3))
* **deps:** update ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie docker digest to 3e89ea9 ([#244](https://github.com/Niecke/tiny-crm/issues/244)) ([9f9c4bc](https://github.com/Niecke/tiny-crm/commit/9f9c4bc1579e733cf6f3cd3a386e067670abcb8d))
* **frontend:** highlight today's date in calendar date picker ([#263](https://github.com/Niecke/tiny-crm/issues/263)) ([07c1064](https://github.com/Niecke/tiny-crm/commit/07c10642a809eaf91071b135830cef1e02fcd41e)), closes [#256](https://github.com/Niecke/tiny-crm/issues/256)
* offer 50 records in picker dropdowns and say when more exist ([#270](https://github.com/Niecke/tiny-crm/issues/270)) ([a656fd3](https://github.com/Niecke/tiny-crm/commit/a656fd36942e9a3d473efecfdeef3fb05bf2b3b7))

## 0.1.0 (2026-10-01)


### Features

* add event as an interaction kind ([#209](https://github.com/Niecke/tiny-crm/issues/209)) ([71459ae](https://github.com/Niecke/tiny-crm/commit/71459aed0ac8c66a1cc0d75d033148d9de0f48a2))
* add inbox and a PWA for sharing on android ([#175](https://github.com/Niecke/tiny-crm/issues/175)) ([afdd17b](https://github.com/Niecke/tiny-crm/commit/afdd17bfeab002b7929e2c9e2b049de7e5eda995))
* add React Aria with OpenAPI specs and the organization tab ([#172](https://github.com/Niecke/tiny-crm/issues/172)) ([9f5fb79](https://github.com/Niecke/tiny-crm/commit/9f5fb790053369af1ecf9bed8aa2be5e8cb4f413))
* add staging ([#168](https://github.com/Niecke/tiny-crm/issues/168)) ([7054a6d](https://github.com/Niecke/tiny-crm/commit/7054a6d65af2e4f40848e137b106b6ec1be07a23))
* add version to system tab ([#177](https://github.com/Niecke/tiny-crm/issues/177)) ([9f42918](https://github.com/Niecke/tiny-crm/commit/9f42918be70ad78fee1daea71268af2522a1eff3))
* adding forntend tests for react ([#215](https://github.com/Niecke/tiny-crm/issues/215)) ([2ad401c](https://github.com/Niecke/tiny-crm/commit/2ad401c0fab8d8c7cde20e0f3661ed3df75b5ea0))
* adding the dashboard [#138](https://github.com/Niecke/tiny-crm/issues/138) [#122](https://github.com/Niecke/tiny-crm/issues/122) ([#173](https://github.com/Niecke/tiny-crm/issues/173)) ([eb13f9a](https://github.com/Niecke/tiny-crm/commit/eb13f9ad9fa052eb2770735b840d4a61bee37797))
* Disable the public API docs in production ([#200](https://github.com/Niecke/tiny-crm/issues/200)) ([1cdfcb1](https://github.com/Niecke/tiny-crm/commit/1cdfcb19082728974941da41b35ca44cfd90f8fd))
* fix broken password change ([#205](https://github.com/Niecke/tiny-crm/issues/205)) ([d172a95](https://github.com/Niecke/tiny-crm/commit/d172a959beb71ba57b77ef13fda68a7a962d8bc9))
* Freeze the Flutter app ([#212](https://github.com/Niecke/tiny-crm/issues/212)) ([0298ada](https://github.com/Niecke/tiny-crm/commit/0298ada6571617c655a80e5d3f316d3ab668fa1b)), closes [#123](https://github.com/Niecke/tiny-crm/issues/123)
* **frontend-next:** account page and password change ([#179](https://github.com/Niecke/tiny-crm/issues/179)) ([3e80624](https://github.com/Niecke/tiny-crm/commit/3e8062478407b0069c19fc0a52dc5ef5bb2aa659))
* **frontend-next:** contacts list, record page and form ([#181](https://github.com/Niecke/tiny-crm/issues/181)) ([06b0562](https://github.com/Niecke/tiny-crm/commit/06b0562e488dad9672c5f6e20ef209c57ccc4617))
* **frontend-next:** deals — pipeline board, list, record page, form ([#189](https://github.com/Niecke/tiny-crm/issues/189)) ([2bc691a](https://github.com/Niecke/tiny-crm/commit/2bc691a177c720aa0e88c8283e0643f5cf0375f3))
* **frontend-next:** documents — grid, upload, viewer, record tabs ([#187](https://github.com/Niecke/tiny-crm/issues/187)) ([346a4f6](https://github.com/Niecke/tiny-crm/commit/346a4f632cf2b941544adba0148d82eb1880cbef))
* **frontend-next:** interactions — planned, log, form and record tabs ([#185](https://github.com/Niecke/tiny-crm/issues/185)) ([dbba414](https://github.com/Niecke/tiny-crm/commit/dbba41427d9d76aeb187c778ee88a0e85ccf098e))
* **frontend-next:** projects with list-based linked records ([#191](https://github.com/Niecke/tiny-crm/issues/191)) ([ea6767a](https://github.com/Niecke/tiny-crm/commit/ea6767af8d327804b90f470b528234727050ed14))
* **frontend-next:** tasks with priority at a glance ([#183](https://github.com/Niecke/tiny-crm/issues/183)) ([2781192](https://github.com/Niecke/tiny-crm/commit/27811922b016a234b3d95d94dc96bbcd992a2d2c))
* **frontend-next:** watches — sources, sweeps and the due badge ([#193](https://github.com/Niecke/tiny-crm/issues/193)) ([cf2e197](https://github.com/Niecke/tiny-crm/commit/cf2e19784b975f25f745fe5f9263f2501675819b))
* interaction kind event ([#214](https://github.com/Niecke/tiny-crm/issues/214)) ([08a115e](https://github.com/Niecke/tiny-crm/commit/08a115e44195b403013e896e64cb18ce3bf66398))
* react skeleton with login ([#170](https://github.com/Niecke/tiny-crm/issues/170)) ([2926776](https://github.com/Niecke/tiny-crm/commit/292677622442ac0a04b6a8048c2cc5808ee73e21))
* ReDoS in capture parser edge trimming (CodeQL py/polynomial-redos) ([#218](https://github.com/Niecke/tiny-crm/issues/218)) ([c2335e9](https://github.com/Niecke/tiny-crm/commit/c2335e9a5b495e59584664b644e68ed90bfe0602)), closes [#210](https://github.com/Niecke/tiny-crm/issues/210)
* release pipeline ([#163](https://github.com/Niecke/tiny-crm/issues/163)) ([6661eb4](https://github.com/Niecke/tiny-crm/commit/6661eb4be0b0c27787ad2c627e20a75c5829765a))
* system tab ([#176](https://github.com/Niecke/tiny-crm/issues/176)) ([a40e451](https://github.com/Niecke/tiny-crm/commit/a40e451ba966263045b6e619f7a5a88761ec994d))
* T23 · Password reset, and the mail sender it needs ([#202](https://github.com/Niecke/tiny-crm/issues/202)) ([bf90dd2](https://github.com/Niecke/tiny-crm/commit/bf90dd253265cda33a3c96c6252a4fb21c6ff48d))
* T24 · Short-lived tokens with refresh, and a real logout ([#208](https://github.com/Niecke/tiny-crm/issues/208)) ([e324b00](https://github.com/Niecke/tiny-crm/commit/e324b00176d37f230085bcef5d516c6d5078285b)), closes [#133](https://github.com/Niecke/tiny-crm/issues/133)
* T42 · Deal stage timestamps and stage-change events ([#217](https://github.com/Niecke/tiny-crm/issues/217)) ([4ecac60](https://github.com/Niecke/tiny-crm/commit/4ecac60eae8790c2185f4af1ed3d163a6f977d40)), closes [#115](https://github.com/Niecke/tiny-crm/issues/115)
* T43 · Deals with no next step, in the morning briefing ([#219](https://github.com/Niecke/tiny-crm/issues/219)) ([337dca3](https://github.com/Niecke/tiny-crm/commit/337dca3f4ff5c5ec8ddc311a31316325a41c43e8)), closes [#116](https://github.com/Niecke/tiny-crm/issues/116)


### Bug Fixes

* **deps:** update docker.io/library/python:3.14-slim docker digest to 51dafde ([#174](https://github.com/Niecke/tiny-crm/issues/174)) ([b45a30d](https://github.com/Niecke/tiny-crm/commit/b45a30d2d4de174b5fe7ddd75982726cc93683dc))
* **deps:** update docker.io/library/python:3.14-slim docker digest to caaf356 ([#158](https://github.com/Niecke/tiny-crm/issues/158)) ([3984d89](https://github.com/Niecke/tiny-crm/commit/3984d8995a0eba13dbccb92f83dd0059e8276bc8))
* **deps:** update ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie docker digest to 00c63b2 ([#195](https://github.com/Niecke/tiny-crm/issues/195)) ([7cb948a](https://github.com/Niecke/tiny-crm/commit/7cb948a84df317642fa8ce881f39e9c9bebdc575))
* **deps:** update ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie docker digest to 99bc64e ([#196](https://github.com/Niecke/tiny-crm/issues/196)) ([6db4123](https://github.com/Niecke/tiny-crm/commit/6db4123ac2a6576a4942dceb6b007232c203d45b))

## Changelog
