# Agent Skills × Freedom × Justice — 疎結合統合設計書

- 日付: 2026-12-19 (JST)
- 状態: **PROPOSED / HUMAN_OWNER_DESIGN_DECISION**
- 対象: yohi/agent-skills, yohi/freedom, yohi/justice, yohi/dotfiles-ai
- 読者: Human Owner（採択・範囲決定用）
- 本書は設計判断資料であり、実装計画・独立レビュー結果・実機受入結果・実装開始承認ではない。

## 1. 結論と判断事項

**推奨案 C: 既存 Skill / Native Agent / Advisory の連携を再利用し、dotfiles-ai を合成点とする。製品の統合や新しい Plugin 間 API は不要。**

調査前の「agent-delegation Skill を新設する」案は撤回する。Justice は既に Delegate 判断に特化した `justice-delegation-policy` を同梱し、dotfiles-ai はその Map を有効化するだけでなく Freedom の Agent ID に実際に Request を結び付けるレンダラーを備えている。agent-skills にも `superpowers-review-gate` が新設されている。新設すべきなのは重複した指示ではなく、未配布の既存 Skill の選択的配布、契約の明文化、現行 pin に基づく小規模な利用実証である。

| 判断 | 推奨 | 理由 |
|---|---|---|
| D1: リポジトリ境界 | 4 repo 独立維持 | OpenCode 固有コードを共通 Skill に持ち込まない |
| D2: 最初の導入 | 既存 pin 維持・既存 Skill 利用 | 互換性変更と統合価値を切り分ける |
| D3: review-gate | 必要な場合のみ APM 選択配布 | 既存の review / loop control を再利用 |
| D4: Freedom 0.7.0 / Justice 6.10.0 | 初期統合と分離した任意の更新 | master と配備 pin の差、権限や観測の契約変更を混同しない |
| D5: 汎用委譲 Skill | 初期不要、実需が出た場合のみ | 既存 global guidance / Superpowers / Justice Skill と重複する |
| D6: 8 Agent の追加結線 | 初期は現行 3 Agent のまま | 現行 Freedom pin と renderer は3体。役割増加を依存条件にしない |

採択後の最小単位は「現行設計を維持した統合利用を1回実証する」。D3 は実証に必要なら同じ承認範囲で追加する。全4 repo への変更は成功条件ではない。今回の作業では変更しない。

## 2. PROJECT_GOAL / 権限境界

- PROJECT_GOAL: Human Owner が定めた目的を、適切な専門 Agent・モデル・Skill を用いて安全かつ少ない手続きで達成する。OpenCode 以外でも共通 Skill を再利用できること。
- DELIVERABLES: 本設計書1点。現行実装に即した構成、境界、配布・設定、失敗時の処理、最小導入と acceptance、判断事項。
- SUCCESS_CRITERIA（設計）: 既存機能と提案を区別し、4 repo の責務・依存・変更要否と未確認条件が明確。Owner が採択、限定採択、保留を選べる。
- AUTHORITY: 今回は GitHub コネクタによる読み取り調査と文書作成・保存のみ。実装、GitHub書き込み、Issue作成、実行環境変更、追加レビュー、後続 Task 自動開始は禁止。
- HOLD_SCOPE: 実装・設定変更・配備・実機試験・権限拡大・リリース更新は未承認。既存許可済みの運用を本書により新たに禁止するものではない。
- STOP: 本書納品後、HUMAN_OWNER_DESIGN_DECISION で終了。未確認事項から独立レビュー Task を生成しない。

## 3. 調査方法・固定 Identity

GitHub コネクタの repository metadata で4 repo がすべて default branch = master と確認し、master commit を取得。その SHA を ref に指定して以下を読んだ。調査時点の master のスナップショットであり、手元 PC の状態とは異なる。リリース資産の実ダウンロード・稼働中の設定・実効権限・CI再実行は対象外。

| Repo | master HEAD（固定） | 確認した状態 |
|---|---|---|
| agent-skills | [95566a3822c54845d9de08b364fd869eea7734df](https://github.com/yohi/agent-skills/commit/95566a3822c54845d9de08b364fd869eea7734df) | PR #32 review-gate 追加 |
| freedom | [b4c7e636ab68d4365fb3e23d8eda27a4f22533f7](https://github.com/yohi/freedom/commit/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7) | package 0.7.0 / release-please commit |
| justice | [76cec6343137fdf77ca01e2f99b0c44c0057b412](https://github.com/yohi/justice/commit/76cec6343137fdf77ca01e2f99b0c44c0057b412) | package 6.10.0 / review digest |
| dotfiles-ai | [f2daf3c8ad73992d3643b11920ca106907b307aa](https://github.com/yohi/dotfiles-ai/commit/f2daf3c8ad73992d3643b11920ca106907b307aa) | PR #212 Aegis Host V2 追加、統合設定あり |

package.json・CHANGELOG・コードを README の旧記載より優先する。なお package の version と release commit は配布先の取得可能性を証明しない。Code search の一部は429/空結果、推測パスの一部は404だったが、実在パスを検索結果やコミット差分から取得して主要契約を確認した。全 tree や全テストの網羅監査ではない。参照は末尾の固定 SHA リンク。

## 4. 現状の連携（新規実装不要の部分）

### 4.1 agent-skills

- `skills/<name>/SKILL.md` が共通手順の編集元。name/description、必要な references/scripts、段階的読み込みを採用。AGENTS.md と docs/skill-authoring.md が authoring 契約を保持。validate-skills.js は構造、既知 Skill 参照などを点検する。[A1–A3]
- skills/README.md の一覧には agent-driven-setup、codecov-coverage、doc-sync-verifier、git-master、github-quality-setup、github-release-packages、makefile-organization、superpowers-review-gate、temporary-credential-agent がある。これはREADME掲載一覧で全ディレクトリ走査ではない。
- superpowers-review-gate は設計/実装計画の読み取りレビューと文書限定是正プロンプトを担当、Implementation Readiness と Document Readiness を区別。re-review-and-loop-control.md に Finding ID 保持、同じ根因の重複回避、HOLD局所化、追加調査の5要件が実装済み（指示文）。是正プロンプトは権限を与えない。[A4–A5]
- 実行制御やモデル選択の実装元ではない。Skill をロードしても Permission は増えない。

### 4.2 Freedom

- master の package は 0.7.0、peer @opencode/plugin 2.5.1、./server export のみ。README と v3 guide の「未公開」記載は release commit/manifest と不整合。コード上の v3 実装存在と公開物取得可否を分ける。[F1–F2]
- 8体: Kira implementer, Andrew review, Meyrin exploration, Lacus strategy, Cagalli requirements, Athrun architecture, Mu diagnosis, Erica evidence/research。各 Agent の役割と permission は分離され、任意の専門家であり orchestrator ではない。
- src/server.ts: parseOptions → 同一 immutable policy snapshot による Guard と native agent projection → evaluate / execute.before を登録してから AgentRegistry.register。失敗時の cleanup は agent を先に撤去。Session Preparation / handoff は G3 HOLD、登録されない。[F3–F5]
- v3 の `policy` と旧 `permissions` は排他。既定は v0.6.0 系。v3 は Owner 定義 profile を agent ごとに解決して native action/resource/effect を投影。固定 HOLD、action ceiling、assert-less tool、MCP namespace、strict URL、Code Mode fetch を補完。v3 を指定しただけで全 Agent が従来同様の read-only とは限らない（Owner 設定が決める）。
- 既定では Kira が edit 可・shell ask、他7体 read-only 系、skill native load 可、追加 delegation は deny。実行権限は実際に使う version/設定/host の結果で確認する。Guard は後続 hook の変更を防ぐ OS sandbox ではなく、final_host_effect は UNKNOWN。衝突により user-defined Agent が優先される経路もある。[F6–F8]
- **現行 dotfiles pin は 0.2.0**。master の8体/v3 を現行環境に存在すると仮定しない。0.2.0 に対する個別コード読み取りは今回未実施、3体と既存権限は現行 dotfiles docs の記載が根拠。

### 4.3 Justice

- master package 6.10.0、peer @opencode/plugin 2.3.2 || 2.5.1、server/TUI/core 等 export、skills を配布 package に含む。
- `options.delegation` は既定 OFF、roles は explorer / implementer / task-reviewer / final-reviewer。値は Justice Request ID（1個または1–4個）、Agent ID ではない。未指定は同名 Request を探す。明示 Request 不在なら Map 全体を抑止。未登録/primary-only/eligible の表示は native agent.list に基づくが、権限は NOT_EVALUATED。[J1–J3]
- Map は確認済み Root Session かつ native tools に subagent がある場合のみ context hook で生成。毎回 native agent.list から登録を確認。上限1200文字、marker で重複抑止。対象 location が不明、設定不正、agent list unavailable 等は抑止。linked worktree の関連改善は調査対象 master に含まれるとは仮定しない。
- `justice-delegation-policy` は package 内 asset を読み、skill.transform で登録。失敗時は skill pointer 無しの Map へ縮退。Map、S4、Daily、Presets は別の opt-in。S4 の利用有無は委譲認可とは無関係。[J4–J5]
- 既存 Policy Skill が native vs subagent-driven の判断、Owner precedence、明示モデル、再委譲回避、review loop を扱う。**同内容の新 agent-delegation は重複**。S4 はモデル推薦であり自動適用/dispatch/実効権限保証をしない。
- 6.10.0 の Review Digest は Current Session / Project / Raw を区別。report や review claim は観測結果であり、採択・証拠の完全性・review correctness を保証しない。Map diagnostics の登録・追加カウントは provider delivery / skill load / child execution の証明ではない。[J6–J8]
- dotfiles pin は 6.8.0。最新診断/Review Digest を現行 pin の受入条件にしない。6.8.0 の tag 実装は今回別読していないため、現行 Dotfiles 設定と文書から確認した契約に限定する。

### 4.4 dotfiles-ai（既に合成点）

実コードを読んだ結果、前回の概念案より連携が進んでいる。

- apm.yml: APM 0.40.0 / OpenCode 2.5.1、Superpowers v7.0.2 を APM と Native bootstrap で同一 pin。Host V2 allowlist = superpowers, justice, opencode-quota, freedom, akane, aegis。Justice 6.8.0 / Freedom 0.2.0。Host と Sandbox を分ける。[D1]
- `x-host-v2-plugins.justice_delegation.enabled: true`、implementer=[implementer, mechanical, complex-implementer]、task-reviewer=reviewer、final-reviewer=architect。explorer は同名 Request に任せる。presets も opt-in。
- `host/opencode2/sync_apm.py` は allowlist から exact package 宣言を選び、Justice の presets/delegation だけを厳密検証して option object に投影。他 Plugin object は一般には受理しない。Freedom は string package のまま。よって v3 policy を有効化するなら単なる YAML 追加では足りず、投影・検証・所有権の限定変更が必要。初期不要。[D2–D3]
- `_scripts/justice_profile.py` は Request ID の完全一致を検証し、personal→standard / work→work のモデル差を単一 Global policy に展開。source の元 Agent policy、provider catalog、disabled_models、モデル fallback を検証する。Freedom package の存在を要求するが、実機 Agent 登録成功までは保証しない。Freedom を外して profile renderer をそのまま使うことはできない。Justice/Freedom製品が独立であることと、選択した統合 profile の依存を区別。[D4–D5]
- apm.yml に依存する自作 Skill は git-master、github-quality-setup、github-release-packages、temporary-credential-agent、agent-driven-setup の5本（doc-sync-verifier はコメントアウト）。lock は個別の実解決 commit を保持し、5本が同一 commit とは限らない。superpowers-review-gate は manifest に無い。現行配備の全 Skill inventory は未確認。[D1,D6]
- APM stage から Host private adapter、共通 .agents/skills runtime、SkillPort、設定済みクライアントへの配布経路を既に持つ。refresh_runtime_skills は managed receipt によって古い管理対象だけ除去し、失敗時 backup/rollback。symlink 不正や unsafe path は拒否。Host SkillPort は private path。他クライアントは既存 adapter を利用。生成 json を直接編集しない。つまり新 installer / sync service は不要。[D2,D7–D9]
- global-rules/AGENTS.global.md の Delegation 節が既に「許可され有益な場合に Native、Justice Map / Policy Skill があれば参照、Owner review limit と model/provider policy 遵守」を規定。[D10]

### 4.5 既存 Request の実際の結線

`ROLE_AGENTS` / `AGENT_DEFAULTS` が SSOT projection 上の binding。次の表はソースから読み取った生成先であり、実行結果ではない。

| Request ID | Native Agent | Mapとの関係 |
|---|---|---|
| controller / planner / writer | general | 親・計画・文書 |
| explorer | freedom/meyrin | explorer（同名） |
| implementer / mechanical / complex-implementer | freedom/kira | implementer 候補群 |
| debugger | freedom/kira | Requestあり、Map明示候補外 |
| reviewer / spec-reviewer / plan-reviewer | freedom/andrew | task-reviewer は reviewer |
| architect | freedom/andrew | final-reviewer |
| librarian | explore | 外部調査・検索用の Native 候補（実権限は別確認） |

**重要:** final-reviewer が architect Request を参照していても、現状 Agent は Andrew。Athrun ではない。Athrun への単純差し替えは既存 review 責務とモデル policy を壊し得る。8体への拡張時は role/request/category/default/policy/renderer の整合が必要であり、初期には変更しない。

## 5. 設計比較と採択理由

| 方式 | 利点 | 問題 | 判断 |
|---|---|---|---|
| A: monorepo/単一製品 | 一括管理 | client横断性、独立release、障害分離を失う | 不採用 |
| B: Freedom→Justice直接API、共通 orchestrator | 機械的連携 | 既存 Native と二重化、SDK・Hook互換・循環依存、権限誤認 | 保留。実測不足で導入しない |
| C: Skill + Native + SSOT projection | 現行機能ほぼ再利用、差分が小、他clientに移植可 | 指示遵守や実行時利用は保証しない | **推奨** |

## 6. 目標アーキテクチャとSSOT

```mermaid
flowchart TD
    H[Human Owner: scope / approvals / stop]
    D[dotfiles-ai: APM pins / profile / bindings]
    A[agent-skills: portable task & review skills]
    S[Superpowers: development methodology]
    F[Freedom: native agents & permission guard]
    J[Justice: Delegation Map / S4 / evidence]
    N[Client native parent / subagent / tools]
    H --> D
    H --> N
    D -->|APM distribution| A
    D -->|APM and native bootstrap| S
    D -->|Host plugin selection| F
    D -->|Request projection| J
    A -->|procedural guidance| N
    S -->|workflow| N
    F -->|native definitions and guard| N
    J -->|advice, never authorization| N
    N -->|observations| J
    N -->|evidence and result| H
```

図は論理責務であり Hook 順序の保証ではない。

| 情報・契約 | 編集元 / 所有者 | 消費元 |
|---|---|---|
| 共通作業手順・Review readiness | agent-skills の各 SKILL.md/references | native skill loader / SkillPort |
| 開発方法論 | 選択した Superpowers 版 | parent/child |
| OpenCode 固有の委譲判断 | Justice 同梱 policy skill | parent |
| 専門 Agent ID・役割・Guard | Freedom | Native host |
| モデル候補・Request→Agent | dotfiles-ai の justice.source.jsonc + justice_profile.py + apm.yml | 生成 Global justice.jsonc → Justice |
| 運用全体の短い guidance | global-rules/AGENTS.global.md | 各 client |
| 配布 pin、lock、profile、管理済みファイル | dotfiles-ai | 既存 managed writer |
| ツール許可 | Owner policy + Native + Freedom guard 等 | host |
| 最終承認 | Owner の明示指示 | parent |

新規 service、共有 DB、永続化、Plugin 同士の import、起動順に依存する cross-call、認可 broker は作らない。役割名を複数の Skill に複写しない。Freedom の prompt は一般の依頼を処理でき、特定の外部 Skill や Justice が無い場合も独立動作する。

## 7. 統合利用契約

1. 親 Agent は目的、Task ID、対象 repo/ref、許可された操作、完成条件、停止条件、review制限を Owner 指示から抽出。既存 project AGENTS を読み、関連 Skill だけロードする。
2. Superpowers は適合する場面で利用。実装前 doc review が明示承認され必要なときは superpowers-review-gate。承認無しで review を追加しない。
3. 実行方式は Owner の native / subagent-driven 指定を守る。auto は Task 分離性・専門性・context/cost・risk で選び、適宜親が直接実行。追加承認工程を増やさない。
4. OpenCode では実際に Map が出ていれば参照し、Native が列挙する Agent、現在の Permission、Requestとの整合を確認。Map の登録状態だけで dispatch しない。利用できなければ正規 Native 機能または許可済み inline。明示的な委譲必須なら勝手に省略せず Owner 判断。
5. モデルは明示 Owner 指定→許可済みモデル policy（該当する S4 候補等）。既定 model に黙って切替えない。S4 UNKNOWN は AVAILABLE に昇格しない、fallback は明示許可の範囲のみ。Native model 引数仕様・host の既定挙動は実配備版の確認に従う。
6. 子 Agent に引き渡すのは最小限の Task 契約（目的、対象、禁止、期待成果物、モデル条件、必要な関連資料、停止条件）。秘密・無関係なWorkデータ・親の全コンテキストを無条件に転送しない。役割外の shell/MCP/Git 操作を親が自動代行して deny を回避しない。
7. 子は成果物と根拠を返し停止。Native subagent 呼出を委譲観測とする。primary agent switch や @mention は独立セッションを保証しない。親が必要な test / Git evidence を許可範囲で収集。Justice Daily/S4 は選択的 opt-in。
8. 親の完了報告は「達成、観測した証拠、未確認、具体的失敗、残余リスク、Owner 未承認事項」。次のTaskは自動生成しない。

### 任意の引き渡し形式（文面契約、機械的 schema ではない）

```yaml
task_id: <owner-approved task>
goal: <result>
scope: <repo, ref, files, allowed operations>
role: <requested role/agent if relevant>
request_id: <existing Justice Request if relevant>
model_constraint: <approved provider/model policy>
deliverables: [<result>]
acceptance: [<observable evidence>]
hold: [<forbidden actions>]
review_scope: <owner-approved reviews only>
stop_here: true
next_task_started: false
```

未記載の許可を allow と解釈しない。この文面・Skill は権限制御を実装するものではない。

## 8. 権限・Failure handling

| 条件 | 許容する動作 | 禁止する動作 |
|---|---|---|
| Skill がない / load denied | native手順で許可済み範囲のみ続行、必須なら停止 | MCP経由などに切り替えて deny 回避 |
| Agent未登録/primary-only/衝突/identity不明 | 子呼出を避け、明示許可済み inline 又は Owner判断 | Agent 名捏造、親で黙って権限昇格 |
| Map disabled/unavailable | native list と許可が明確なら続行 | Map再有効化の強制、未確認を失敗扱い |
| S4 UNKNOWN/unavailable | 明示許可モデルがあれば続行、無ければ該当実行保留 | 未確認モデル・provider切替、paid fallback |
| tool deny/ask | denyは停止、askは正規Native承認。非対話で人承認を保証できないなら対象操作を実施しない | permission bypass、別Agentで迂回 |
| plugin後続hook/衝突でGuard境界が不明 | 影響する操作をfail-closed、無関係なread-only作業は別途判断 | 役割名を sandbox と扱う |
| Justice観測不可 | 直接証拠で判定。観測必須ならその受入のみ保留 | 0 findings、ON応答、登録成功を完了とみなす |
| APM配布不整合/同名Skill | managed writer の停止・rollbackを利用し Owner報告 | manual cp、symlink差替、generated config 直編集 |
| profile不一致 | active receipt / managed config の状態確認、該当 Work/Personal 操作停止 | 別profileのportal/providerで代用 |

Freedom v3 では Owner policy が旧role ceilingを変更できる。初期は既存 pin・権限を変えない。将来更新時は既存 read-only / Kira shell ask / delegation deny 等を実行証拠で確認。MCP namespace の許可はサーバ内の tool/resource/tenant 安全性と同義でない。Portal と upstream identity の許可も必要。Skill は秘密を出力しない、権限の自己付与をしない。Aegis 等の既存 Hook は初期に変更・無効化せず、組み合わせでの実効権限を必要な範囲で確認。

## 9. レビュー循環を増やさない設計

- review-gate は設計/planに対する明示的な review のみに利用。常時ゲート化や全 Task での強制はしない。
- 実装 Task 内の計画に含まれる承認済み spec/quality review と、完了後の新しい独立レビューは別物。Owner の禁止・回数制限が優先。今回はいずれも追加実施しない。
- Justice 既存 Skill の bounded fix / backlog / stop を再利用。Finding は根因同一なら同じID、重大度と証拠確度、影響する次工程を分ける。固定 rubric を新ラウンドで上げない。
- 初回review＋必要な限定訂正後は Owner checkpoint。新Findingのみを理由に再レビューしない。実害があり権限/データ保全/安全に関わる場合は affected operation を保留。残余リスクは非隠蔽。
- 証拠の状態: OBSERVED_PASS、OBSERVED_FAIL、NOT_RUN、NOT_VERIFIED、UNAVAILABLE、NOT_EVALUATED を区別。これらは報告用語であり Justice 製品の enum を変更する提案ではない。
- Document Ready や PASS は Owner GO ではない。承認されていない commit/push/issue/release/dispatch は実行しない。
- 追加調査は新証拠・成功/失敗による変更・停止条件・費用対効果・許可が明確な場合のみ。そうでなければここで終了可能。

## 10. 配布・変更対象（採択後の候補）

### Initial: ゼロ変更で既存連携を利用（優先）

- 既存 APM、OpenCode 2.5.1、Justice 6.8.0、Freedom 0.2.0、Superpowers 7.0.2 を基準。実機では実際の現在 pin/active profile を確認し、既存環境が異なる場合に強制 downgrade しない。
- parent の既存 global guidance、Map、Policy Skill、3専門 Agent、profile model policy を使う。
- agent-skills の現行配布済み Skill は関連時のみ使用。レビュー前提のない実装・調査で review-gate を強制しない。

### Initial optional: superpowers-review-gate を配布

必要な場合に限り、dotfiles-ai の `dependencies.apm` に1エントリ追加する案（既存 SHA 固定形式、例示で未適用）。

```yaml
# 既存 dependencies.apm 内の追加候補
- yohi/agent-skills//skills/superpowers-review-gate#95566a3822c54845d9de08b364fd869eea7734df
```

同梱 references/assets も欠けずに配布する。APM の承認済み lock 更新手順で resolved_commit/virtual_path/deployed_files を確認し、frozen stage→既存 managed writer→対象 profile の adapter の経路を使用する。root repo 全体のimport、新 install script、skillport個別登録の二重化を避ける。既存管理外 Skill が同名なら上書きしない。上流 Skill 自体は改変不要。指示の重複を防ぐため justice-delegation-policy を agent-skills の配布へ追加しない（Justice 側が唯一の同名 asset owner）。

### 将来 option（別承認）

| Repo | 初期必須 | 後日必要になった場合 |
|---|---|---|
| agent-skills | なし | OpenCodeなしの委譲判断に具体的な gap があれば provider-neutral の小さな共通Skill、既存 review-gate の最小修正。新 skill は validator と authoring規約に従う |
| freedom | なし | 0.7.0 の導入、8 Agentに広げる必要性、v3 profile設定の限定検証 |
| justice | なし | 6.10.0 等へ別 pin 更新、実測上必要な diagnostics 改善 |
| dotfiles-ai | なし（任意配布は apm.yml + lock） | pin更新、8 Agent binding、Freedom v3 option projection の厳密追加、影響する既存testだけ |

v3 option を将来投影する際に何でも通す汎用 options schema は作らない。既存 `_valid_justice_options` を維持し、Freedom の `policy` または legacy `permissions` のいずれかのみに対応する Owner-managed path を別設計。receipt と config writer の単一所有権、Host/Sandbox 分離、work/personal credential境界を維持。8体の追加は現行 `ROLE_AGENTS` の Request set 契約を保ちながら必要な役割だけ順次変更し、設計・調査と独立reviewを混同しない。

## 11. 他クライアントへの移植性

| Client | 共通 Skill | 専門 Agent / モデル | 権限・証拠 |
|---|---|---|---|
| OpenCode V2 | APM runtime + Native Skill | Freedom / Map / S4 / Native dispatch | Native + Guard、Justice観測 |
| Codex | 既存APM target / Skill機構（実配布未確認） | native権限内で client の機能、未提供なら inline | Codex の実行境界/コマンド証拠 |
| Claude Code | 設定済みprofile / APM / native skill adapter | nativeのAgent/モデル機能 | client設定・approval・実行証拠 |
| Gemini/Antigravity | 既存 configured optional adapter/SkillPort | 提供済みの Native 手段のみ | client / upstream境界 |
| Cursor | 共通 SKILL.md を利用する方針 | 対応機能に合わせる | 具体的 dotfiles adapter は未確認 |

共通 Skill は Justice/Freedom 専用 API や Agent ID を必須にしない。クライアントごとに利用可能性を検出し、機能不足時は承認済み inline へ縮退。特定の機能必須なら停止。OpenCode 固有の Permission Guard を他 client が得られると誤認しない。全 client 対応を初期導入の完了条件にしない。

## 12. 実証受入と完了条件（将来のOwner承認対象）

安全な disposable repo / credentials無し / 外部接続と費用を限定した mock host または承認済み実モデルで、1回の完結したTaskを使用。実運用 profile を勝手に変更しない。全件の独立レビューは行わない。ローカル Unit/既存 integration を必要な範囲で使い、成果に結びつかない総当りをしない。

| AC | 期待する観測 | 判定/失敗時 |
|---|---|---|
| AC-01 identity | 実際の host 版、plugin pin、profile、APM lock/receipt を確認 | 不明なら対象実行保留、推測しない |
| AC-02 skill | 既存 relevant skill を Nativeで1回ロード。任意配布時には参照資料含め正しい source SHA、名前重複なし | 登録/一覧だけをload成功にしない |
| AC-03 delegation | Rootから許可済み Native subagentを1回呼び出し、実Agent ID と approved model の観測。必要な専門作業の結果あり | Map・@mentionのみはNOT_PROVEN。権限denyは迂回しない |
| AC-04 permissions | disposable対象で read-only Agentの編集・shell拒否、Kiraの承認必要操作（実行せずask確認）、deny維持等を安全に確認 | 実効権限が不明/逸脱なら対象利用停止 |
| AC-05 evidence | 親が成果・証拠・未確認事項を記録。Justice ON時は該当scopeの観測と区別 | Justice取得不能時は直接証拠。観測必須なら限定保留 |
| AC-06 stop | 許可外write/review/次Task/権限変更なしで終了 | 循環・範囲逸脱なら停止 |
| AC-07 portability | 必要な別client1つで共通Skillを利用できるか確認（要求がある場合のみ） | 未検証clientは明記、OpenCode成功と分離 |

AC-04の否定系は安全な隔離fixtureの操作対象で、実データや本物のcredentialを使わない。結果は PASS/FAIL/NOT_RUN/NOT_VERIFIED の区別。受入終了後の新規 review gate は必須としない。AC-01〜06 は実証の目的に合わせて明示承認された範囲で実施し、Skill追加や別clientの試験は任意。必要な安全性が未確認の場合は該当利用を許可しない。

Rollback: 初期ゼロ変更なら rollback 不要。任意 APM 追加では承認により manifest/lockの当該差分だけ復元し既存 sync/ownership/receipt 手順を用いる。pin更新時も変更前の exact pin と適合する profile snapshot を復元する。途中失敗を全client transactionの成功とみなさない。profile receipt が pending の場合はその状態を報告、削除で見かけの成功にしない。

## 13. 残余リスクと未確認事項

| ID | 根拠と影響 | 取扱 |
|---|---|---|
| R1 | master と dotfiles pin に差がある（観測済み） | 初期更新しない。旧pinコードやartifact存在、現在稼働状態は未確認 |
| R2 | v3 option の dotfiles 投影は未対応（コード確認） | 初期 v3 policy導入をHOLD。将来必要なら限定変更 |
| R3 | guard後続hook/Agent collision/ask unattended は製品上の境界（文書/コード確認） | 実効Permissionを隔離実証。未検証時は影響する操作をfail-closed |
| R4 | skill登録≠load、Map注入≠provider delivery、Request binding≠許可 | 成果と実行イベントを分けて観測 |
| R5 | review-gate未配布、lock内自作skill版が異なる（manifest/lock確認） | 必要な1 skillのみ固定SHAで配布候補。全体更新を強制しない |
| R6 | linked worktreeや他clientの実行、実機profileは未測定 | 必要になった時に限定検証。通常repoで初期前進可能 |
| R7 | Freedom 0.7.0 README/v3 guideの旧リリース表記 | 既知の説明不整合。統合作業で無関係な文書是正を必須にしない |
| R8 | renderer は Freedom package を要求。製品単体独立とprofileの依存が異なる | Freedom無しの managed-profile運用は初期対象外。Justice単体利用は別環境 |
| R9 | Skill/モデル指示をLLMが守ることは強制されない | 実測とNative enforcementで判断。必要に見合う場合だけ追加制御 |

## 14. Human Owner の選択肢

1. **推奨: C案を採択、既存 pin・設定を維持した1回の統合利用実証のみを別途承認する。** 最小コストで機能連携が目的に合うか確認できる。共通Skill追加は必須ではない。
2. C案＋review-gate選択配布を採択する。Doc review が実際に必要な場合で、APM manifest/lock と existing sync の限定変更までを別途承認する。
3. 将来の v3 / 8 Agent / 最新 Justice 更新を先に進める。これは別の互換性・権限変更 Task になるため、初期連携の成功条件にしない。
4. 設計を保留または現行構成の説明として採用し、ここで終了する。

採択は実装・環境変更・commit/pushの包括承認ではない。判断材料は揃っており、追加の設計レビューや Handoff 作成は既定の次工程にしない。

## 15. 固定ソース索引

以下すべて冒頭の master SHA に固定した GitHub参照。記載のテストは読んだテスト定義の証拠で、今回実行していない。

- A1: [agent-skills/AGENTS.md](https://github.com/yohi/agent-skills/blob/95566a3822c54845d9de08b364fd869eea7734df/AGENTS.md)
- A2: [agent-skills/docs/skill-authoring.md](https://github.com/yohi/agent-skills/blob/95566a3822c54845d9de08b364fd869eea7734df/docs/skill-authoring.md)
- A3: [agent-skills/scripts/validate-skills.js](https://github.com/yohi/agent-skills/blob/95566a3822c54845d9de08b364fd869eea7734df/scripts/validate-skills.js)
- A4: [agent-skills/skills/superpowers-review-gate/SKILL.md](https://github.com/yohi/agent-skills/blob/95566a3822c54845d9de08b364fd869eea7734df/skills/superpowers-review-gate/SKILL.md)
- A5: [agent-skills/skills/superpowers-review-gate/references/re-review-and-loop-control.md](https://github.com/yohi/agent-skills/blob/95566a3822c54845d9de08b364fd869eea7734df/skills/superpowers-review-gate/references/re-review-and-loop-control.md)
- A6: [agent-skills/skills/README.md](https://github.com/yohi/agent-skills/blob/95566a3822c54845d9de08b364fd869eea7734df/skills/README.md)
- F1: [freedom/package.json](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/package.json)
- F2: [freedom/docs/permission-v3.md](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/docs/permission-v3.md)
- F3: [freedom/src/server.ts](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/src/server.ts)
- F4: [freedom/src/agents/register.ts](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/src/agents/register.ts)
- F5: [freedom/src/options.ts](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/src/options.ts)
- F6: [freedom/src/guard/guard.ts](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/src/guard/guard.ts)
- F7: [freedom/src/guard/decide.ts](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/src/guard/decide.ts)
- F8: [freedom/src/policy/legacy.ts](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/src/policy/legacy.ts)
- F9: [freedom/CHANGELOG.md](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/CHANGELOG.md)
- F10: [freedom/README.md](https://github.com/yohi/freedom/blob/b4c7e636ab68d4365fb3e23d8eda27a4f22533f7/README.md)
- J1: [justice/package.json](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/package.json)
- J2: [justice/src/core/delegation-map/options.ts](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/src/core/delegation-map/options.ts)
- J3: [justice/src/core/delegation-map/map.ts](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/src/core/delegation-map/map.ts)
- J4: [justice/src/runtime/delegation-map-plugin.ts](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/src/runtime/delegation-map-plugin.ts)
- J5: [justice/src/runtime/delegation-policy-skill.ts](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/src/runtime/delegation-policy-skill.ts)
- J6: [justice/skills/justice-delegation-policy/SKILL.md](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/skills/justice-delegation-policy/SKILL.md)
- J7: [justice/docs/configuration.md](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/docs/configuration.md)
- J8: [justice/docs/usage.md](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/docs/usage.md)
- J9: [justice/src/opencode-v2-plugin.ts](https://github.com/yohi/justice/blob/76cec6343137fdf77ca01e2f99b0c44c0057b412/src/opencode-v2-plugin.ts)
- D1: [dotfiles-ai/apm.yml](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/apm.yml)
- D2: [dotfiles-ai/host/opencode2/sync_apm.py](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/host/opencode2/sync_apm.py)
- D3: [dotfiles-ai/tests/test_host_v2_apm.py](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/tests/test_host_v2_apm.py)
- D4: [dotfiles-ai/_scripts/justice_profile.py](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/_scripts/justice_profile.py)
- D5: [dotfiles-ai/opencode/justice.source.jsonc](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/opencode/justice.source.jsonc)
- D6: [dotfiles-ai/apm.lock.yaml](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/apm.lock.yaml)
- D7: [dotfiles-ai/_scripts/generate-config.py](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/_scripts/generate-config.py)
- D8: [dotfiles-ai/_mk/skills-adapters.mk](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/_mk/skills-adapters.mk)
- D9: [dotfiles-ai/host/opencode2/README.md](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/host/opencode2/README.md)
- D10: [dotfiles-ai/global-rules/AGENTS.global.md](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/global-rules/AGENTS.global.md)
- D11: [dotfiles-ai/tests/test_v3_config_contract.py](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/tests/test_v3_config_contract.py)
- D12: [dotfiles-ai/_scripts/sync_apm_all.py](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/_scripts/sync_apm_all.py)
- D13: [dotfiles-ai/_mk/sync-agents.mk](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/_mk/sync-agents.mk)
- D14: [dotfiles-ai/agent-skills/README.md](https://github.com/yohi/dotfiles-ai/blob/f2daf3c8ad73992d3643b11920ca106907b307aa/agent-skills/README.md)

---

**Checkpoint: HUMAN_OWNER_DESIGN_DECISION**

- design: PROPOSED
- implementation: NOT_STARTED / NOT_AUTHORIZED
- github_write: NONE
- issue_created: false
- additional_review: NOT_STARTED
- runtime_tests: NOT_RUN
- stop_here: true
- next_task_started: false


---

## GitHub 管理参照（2026-12-19 JST、原本保全の追記）

- 管理Issue: [dotfiles-ai #213 — Agent Skills × Freedom × Justice 疎結合統合](https://github.com/yohi/dotfiles-ai/issues/213)
- 関連: [#207 — 既存統合受入の統括](https://github.com/yohi/dotfiles-ai/issues/207)、[#208 — 独立検証環境](https://github.com/yohi/dotfiles-ai/issues/208)。既存の部分受入・HOLD・残余リスクを維持し、同一の実証を反復しない。
- ここより前は Library 原本（38,150 bytes、SHA-256 `d58f7ec2eecd8dfe425860dbd9e0bc3314be8b6af8411043f3b89712e4134345`）の作成時点の記録であり、その本文・固定ソース・履歴は変更していない。
- 今回 Owner が承認したのは設計書保存とIssue作成・相互参照のみ。現在の停止条件は **HUMAN_OWNER_PILOT_DECISION**。実装、実機試験、pin更新、追加レビュー、後続Taskは未承認・未開始。
