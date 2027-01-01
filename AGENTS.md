# maintops

e-Gov・マイナポータルなどのメンテナンス・障害のお知らせを Slack に知らせる。Python 標準ライブラリだけで動かす (3.9 以上)。

- テスト: `python3 -m unittest discover -s tests -t .` (ネットワークに出ない) と `python3 -I scripts/test_bom.py` (3.10 以上)
- `ruff check .`・`ruff format --check .`・`shellcheck install.sh` を通す。ruff の版は `.github/workflows/ci.yml` に合わせる
- Slack の Webhook URL は環境変数からだけ読む。設定・ログ・通知・エラー・テストに本物を書かない
- 取得元を足すときは robots.txt と利用条件を確かめて README に書く。認められるか分からないものは既定で無効にする (ADR 0003)
- 依存や暗号の使い方を足したら `scripts/bom.py` にも載せる (ADR 0004)
- 設計上の判断は `docs/adr/` に ADR を同じコミットで足す。書き方は `docs/adr/README.md`。採用済みの ADR は書き換えない
