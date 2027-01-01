# セキュリティ

## 報告のしかた

公開の Issue には書かず、GitHub の [Report a vulnerability](../../security/advisories/new) から非公開で知らせてほしい。
再現の手順・コミット・OS と Python の版があると助かる。Webhook の URL などの秘密は載せない。

個人で保守しているので、返事や修正の期限は約束できない。

## 直す対象

既定のブランチの最新だけ。

## 特に知りたいもの

- 秘密 (Webhook の URL など) がログ・通知・エラーに出る
- 取得したページやフィードの中身で、任意の Slack のメンションやリンクを送らせたり、処理を止めたりできる
- systemd のサービスが `/var/lib/maintops` の外に書き込める
