#!/usr/bin/env bash
# maintops をこのホストに入れる (root で実行)。再実行すると本体を更新し、設定と状態は残す。
#   sudo ./install.sh            本体・設定の雛形・systemd ユニットを配置
#   sudo ./install.sh --enable   上に加えてタイマーを有効化
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "root で実行してください (sudo ./install.sh)" >&2; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"
PREFIX=/opt/maintops
ETC=/etc/maintops
enable=0
for a in "$@"; do
  case $a in
    --enable) enable=1 ;;
    *) echo "不明な引数: $a" >&2; exit 2 ;;
  esac
done

/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' \
  || { echo "/usr/bin/python3 が 3.9 以上である必要があります" >&2; exit 1; }

echo "-- 本体を $PREFIX に配置"
install -d -m 0755 "$PREFIX"
rm -rf "$PREFIX/maintops.new"
cp -R --no-preserve=mode,ownership "$SRC/maintops" "$PREFIX/maintops.new"
find "$PREFIX/maintops.new" -name __pycache__ -prune -exec rm -rf {} +
chown -R root:root "$PREFIX/maintops.new"
chmod -R u=rwX,go=rX "$PREFIX/maintops.new"
rm -rf "$PREFIX/maintops.old"
[[ -d $PREFIX/maintops ]] && mv "$PREFIX/maintops" "$PREFIX/maintops.old"
mv "$PREFIX/maintops.new" "$PREFIX/maintops"
rm -rf "$PREFIX/maintops.old"
install -m 0644 "$SRC/README.md" "$PREFIX/README.md"

echo "-- 設定 ($ETC)"
install -d -m 0755 "$ETC"
[[ -e $ETC/config.json ]] || install -m 0644 "$SRC/config/maintops.example.json" "$ETC/config.json"
if [[ ! -e $ETC/secrets.env ]]; then
  ( umask 077; printf '%s\n' '# Slack の Incoming Webhook URL を書く (このファイルは 0600 のまま)' 'SLACK_WEBHOOK_URL=' > "$ETC/secrets.env" )
fi
chmod 0600 "$ETC/secrets.env"

echo "-- systemd ユニット"
install -m 0644 "$SRC/systemd/maintops.service" "$SRC/systemd/maintops.timer" /etc/systemd/system/
systemctl daemon-reload
if (( enable )); then
  systemctl enable --now maintops.timer
  echo "タイマーを有効にしました: systemctl list-timers maintops.timer"
else
  echo "次の手順:"
  echo "  sudoedit $ETC/secrets.env                       # SLACK_WEBHOOK_URL=https://hooks.slack.com/services/..."
  echo "  cd $PREFIX && sudo -E python3 -m maintops check   # 取得元が読めるか"
  echo "  sudo systemctl start maintops.service            # 1 回目は基準づくり (9 時以降なら毎日のまとめが届く)"
  echo "  sudo systemctl enable --now maintops.timer"
fi
