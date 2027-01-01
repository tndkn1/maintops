# maintops

e-Gov 電子申請・マイナポータル・デジタル庁が出すメンテナンス・障害のお知らせを定期的に取りに行き、
新しいもの (と題名が変わったもの) を Slack に知らせる。変更がなくても 1 日 1 回は最新のお知らせをまとめて送る。Python 標準ライブラリだけで動き、
systemd のタイマーで 60 分ごとに動かす。

> **個人が作った非公式のツールです。** デジタル庁や e-Gov とは関係がなく、承認も受けていません。
> 通知は遅れたり漏れたりすることがあります。申請の期限などの大事な判断は、必ず公式サイトで確かめてください。

## 取りに行く先 (既定)

| name | 何か | 形 | 通知するもの |
|---|---|---|---|
| `egov` | e-Gov電子申請「e-Govからのお知らせ」 | 公式 RSS 2.0 | 題名にメンテナンス・停止・障害・解消などを含むもの |
| `egov-maintenance` | e-Gov電子申請「メンテナンス情報」 | 一覧ページ (HTML) | 全部。**既定では無効** (下を参照) |
| `mynaportal` | マイナポータル「お知らせ」 | 一覧ページ (HTML、RSS なし) | 題名にメンテナンス・停止・障害などを含むもの |
| `digital` | デジタル庁「新着・更新」 | 公式 RSS 2.0 | マイナポータル・e-Gov などの名前と、停止・障害などの両方を含むもの |

絞り込みの言葉は `maintops/config.py` の `MAINT_WORDS`。取得元ごとに `include` (全部に当たる必要あり) と
`exclude` (どれかに当たれば落とす) を正規表現で書ける。

`egov-maintenance` は、一覧ページの定期取得が e-Gov の利用規約で認められるか確認できていないため、既定では取りに行かない
([ADR 0003](docs/adr/0003-egov-maintenance-off-by-default.md))。無効のままだと、メンテナンス情報のページにだけ載るものは
届かない。規約を自分で確かめて使うと決めたら、`/etc/maintops/config.json` に次を書く。
以前の版から上げるときも、続けて使うならこの設定が要る。

```json
"enable_sources": ["egov-maintenance"]
```

`egov-maintenance` と `mynaportal` は RSS がないため、一覧ページの HTML から記事リンクの URL の形
(`link_pattern`) で拾う。2026-12-30 に実物のページで読めることを確かめた。ページの形が変わると
拾えなくなるので、入れたら最初に `python3 -m maintops check` で、記事が拾えているか見てください。
拾えないときは `link_pattern` を直すか、その取得元を `"enabled": false` にする。

## 「リアルタイム」について

どちらのサイトも、お知らせを押してくれる仕組み (Webhook や push) は出していない。できるのは
「お知らせが掲載されてから、次に取りに行くまで」の遅れで知ることで、既定では最大 1 時間ほど遅れる。
障害そのものを検知するものではなく、障害が起きてからお知らせが出るまでの遅れはそのまま残る。

- 取りに行く間隔は 60 分 (+最大 1 分のずれ)。公式 RSS と一覧ページを 1 回ずつ取るだけで、
  `ETag` / `Last-Modified` で変わっていなければ本文を受け取らない。間隔を縮めすぎないこと
  (e-Gov の利用規約は運営の妨害を禁じ、利用が集中したときは制限があると書いている)
- e-Gov の RSS の `pubDate` は日付だけの意味しかない (時刻は毎日同じ) ため、新着はリンクで見分ける
- e-Gov は同じお知らせの題名に「【12/24更新】」を足して更新する。題名が変わったら「更新」として送る

## 取得元の利用条件

使う前に、各サイトの最新の条件を自分で確かめてください (下は 2026-12-30 時点)。

- e-Gov: [RSS の案内](https://shinsei.e-gov.go.jp/contents/service-policy/rssfeed.html)・[利用規約](https://shinsei.e-gov.go.jp/contents/terms)。
  規約は申請・届出等以外の目的での利用や、運用に支障を及ぼす行為を禁じている。一覧ページを読む `egov-maintenance` が
  これに当たるかは確認できていないので、既定では無効にしている
- マイナポータルのお知らせ: [コピーライトポリシー](https://services.digital.go.jp/copyright-policy)
- デジタル庁: [コピーライトポリシー](https://www.digital.go.jp/copyright-policy)

通知には題名と元の記事へのリンクが載る。通知の内容をほかで公開するときは、出典を書くこと。
10 分より短い間隔にしないこと。

## 新着の見分け方 (状態 DB)

`/var/lib/maintops/state.db` (SQLite) に、取得元とリンクの組ごとに「最後に通知した題名」を持つ。

1. 取得元を初めて読めたときは、今ある記事を基準として登録するだけで、新着としては通知しない (毎日のまとめには載る)
2. 次からは、知らないリンクを「新着」、通知済みと題名が違うものを「更新」として送る
3. Slack が受け付けた分だけ通知済みにする。送れなかった分は次の回にまた送る
4. 一覧から記事が一つも拾えないときは「新着なし」と見なさず取得失敗として数える。
   `alert_after_failures` 回 (既定 2 回 = 約 1 時間) 続けて取れないと、その旨を 1 回だけ Slack に送り、
   取れるようになったらまた 1 回送る。10 分ごとに動かしていた版から上げるときは、`/etc/maintops/config.json` に
   前の既定値の 6 が残っているので 2 に直す (そのままだと知らせるまで約 6 時間かかる)

## 入れ方

```sh
sudo ./install.sh
sudoedit /etc/maintops/secrets.env        # SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
cd /opt/maintops
sudo python3 -m maintops check            # 取得元が読めるか (状態は変えない)
sudo systemctl start maintops.service     # 1 回目は基準づくり (9 時以降なら毎日のまとめが届く)
sudo systemctl enable --now maintops.timer
journalctl -u maintops.service            # ログ
```

| 場所 | 中身 |
|---|---|
| `/opt/maintops/maintops/` | 本体 |
| `/etc/maintops/config.json` | 設定 (書いたところだけ既定値を上書き) |
| `/etc/maintops/secrets.env` | Slack の Webhook URL (0600)。設定ファイルには書けない |
| `/var/lib/maintops/state.db` | 状態 DB |

サービスは `DynamicUser` の一時ユーザーで動き、書き込めるのは `/var/lib/maintops` だけ。

## コマンド

```sh
python3 -m maintops run [--dry-run]   # 取得して送る (--dry-run は送らずに中身を表示)
python3 -m maintops check [name...]   # 取得と読み取りだけ
python3 -m maintops test-notify       # Slack に試しの 1 通
python3 -m maintops status            # 状態 DB の中身
```

## 通知

1 通に 20 件まで。種類ごとに記号を付ける (:rotating_light: 障害・不具合、:wrench: メンテナンス・停止、
:white_check_mark: 解消・復旧、:information_source: その他)。`slack.mention` に `<!here>` などを書くと、
`mention_on` (`incident` / `maintenance` / `new` / `any`) に当たる通知のときだけ付ける。

### 毎日のまとめ

前回から変更がなくても、毎日 9 時 (日本時間) 以降の最初の回に、取得元ごとの最新のお知らせを 3 件まで 1 通にまとめて送る。
取得できなかった取得元は、その旨と、最後に取得できたときの内容を載せる。メンションは付けない。
送れなかったときは次の回にまた送る。時刻を変えるか止めるには `/etc/maintops/config.json` に書く。

```json
"daily_summary": {"enabled": true, "hour": 9}
```

## 試験

```sh
python3 -m unittest discover -s tests -t .
```

ネットワークには出ない (取得と Slack は差し替えて試す)。

## SBOM と CBOM

CI のたびに CycloneDX 1.6 (JSON) で作り、成果物 `bom-<コミット>` に残す。手元でも作れる (Python 3.10 以上)。

```sh
python3 -I scripts/bom.py sbom
python3 -I scripts/bom.py cbom   # 動かした環境の OpenSSL で有効なもの
```

## Cloudflare Workers にしなかった理由

`docs/adr/0001-run-on-localhost.md`

## 脆弱性の報告

[SECURITY.md](SECURITY.md)

## ライセンス

[MIT](LICENSE-MIT) か [Apache-2.0](LICENSE-APACHE) のどちらかを選べる。取得元のお知らせの内容は対象外で、各サイトの条件に従う。
