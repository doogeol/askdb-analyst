# 중계 서버(선택) 운영 안내

PC끼리 직접 연결하지 못할 때를 위한 선택 기능입니다. 이 문서의 서비스 등록과 방화벽 설정은 **관리자가 직접**
합니다. askdb는 서비스, 로그인 항목, 방화벽 규칙을 만들지 않습니다.

## 실행

화면에서는 설정의 '중계 서버 모드'를 켜고 '중계 서버' 메뉴에서 시작합니다. 이때는 askdb가 켜져 있는 동안에만
동작합니다. 화면 없이 실행하려면:

```
askdb hub serve --data /경로/hub-data --address 10.0.0.5 --port 8791
```

- 비밀번호를 묻습니다. 스크립트에서는 `--password-stdin` 으로 표준 입력 한 줄을 넘깁니다. 처음 비밀번호는 관리자에게
  받은 값을 씁니다.
- 처음 비밀번호를 바꾸기 전에는 이 PC 안(127.0.0.1)에서만 열립니다. 먼저 `askdb hub password --data …` 로 바꾸세요.
- 그 밖에 `--address all`, `--no-mailbox`(명단만), `--directory closed`(명단 숨김)를 쓸 수 있습니다.
- 다른 터미널에서: `askdb hub invite`(허브 코드), `askdb hub members`(목록), `askdb hub members approve <번호>`
  (승인), `reject`/`block`/`unblock`/`remove`, `askdb hub stats`.

## 서비스로 두기 (수동)

비밀번호를 파일에서 읽게 할 때는 그 파일의 권한을 본인만 읽게 하세요(`chmod 600`).

### Linux: systemd 사용자 서비스

`~/.config/systemd/user/askdb-hub.service`

```
[Unit]
Description=askdb hub

[Service]
ExecStart=/bin/sh -c '/usr/local/bin/askdb hub serve --data %h/askdb-hub --address 10.0.0.5 --password-stdin < %h/askdb-hub.pw'
Restart=on-failure

[Install]
WantedBy=default.target
```

```
systemctl --user daemon-reload
systemctl --user enable --now askdb-hub
loginctl enable-linger "$USER"   # 로그아웃해도 계속 실행
```

### macOS: LaunchAgent

`~/Library/LaunchAgents/local.askdb.hub.plist`

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.askdb.hub</string>
  <key>ProgramArguments</key><array>
    <string>/bin/sh</string><string>-c</string>
    <string>/usr/local/bin/askdb hub serve --data "$HOME/askdb-hub" --address 10.0.0.5 --password-stdin &lt; "$HOME/askdb-hub.pw"</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
```

`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.askdb.hub.plist`

### Windows: 작업 스케줄러 또는 NSSM

`hub.cmd` 를 만듭니다.

```
@echo off
"C:\askdb\askdb.exe" hub serve --data "C:\askdb-hub" --address 10.0.0.5 --password-stdin < "C:\askdb-hub.pw"
```

- 작업 스케줄러: 작업 만들기 → 트리거 '로그온할 때' → 동작 '프로그램 시작'에 `hub.cmd` → 설정에서 '작업을 중지할
  시간 제한'을 끕니다.
- NSSM: `nssm install askdb-hub C:\askdb\hub.cmd`, `nssm start askdb-hub`.

세 운영체제에서 서비스로 계속 돌리는 것은 **미검증**입니다.

## 방화벽

`askdb hub serve` 와 화면이 현재 포트의 명령을 보여 줍니다. 직접 실행하세요.

- Windows(관리자 명령 프롬프트):
  `netsh advfirewall firewall add rule name="askdb hub 8791" dir=in action=allow protocol=TCP localport=8791`
- Linux(ufw): `sudo ufw allow 8791/tcp`
- Linux(firewalld): `sudo firewall-cmd --add-port=8791/tcp --permanent` 다음 `sudo firewall-cmd --reload`
- macOS: 처음 연결이 들어올 때 뜨는 허용 창, 또는 시스템 설정 › 네트워크 › 방화벽.

## 백업과 복원

`askdb hub backup 파일.zip` 또는 화면의 백업. 데이터베이스, 중계 서버의 키(identity.json), 비밀번호 확인 정보
(admin.json)가 들어 있습니다. **키가 들어 있으니 안전한 곳에 두세요.** 맡아 둔 자료 파일은 넣지 않으며(보낸 PC가 다시
올립니다), 키를 잃으면 모든 PC가 다시 등록해야 합니다. 복원은 화면에서 하며 중계 서버가 멈춘 상태가 됩니다.

## 보관과 정리

한 PC당 1GB, 한 번에 200MB, 우편 한 통 64KB에 받는 PC당 500통, 분당 120번, 디스크 여유 1GB 미만이면 받지 않습니다
(설정에서 바꿀 수 있습니다). 새 전체본보다 오래된 자료는 받는 PC가 모두 가져갔거나 30일이 지나면 지우고, 우편은 30일이
지나면 지웁니다. 180일 동안 접속하지 않은 PC는 목록에 알려만 주고 지우지 않습니다.

## 운영자가 볼 수 있는 것과 없는 것

- **볼 수 있음**: PC의 이름·번호·공개 키·주소·마지막 접속, 누가 누구에게 얼마나 큰 것을 언제 보냈는지(묶음은 번호만),
  사용량과 로그.
- **볼 수 없음**: 노트·보고서의 내용, 제목, 파일 이름, 제안의 글. 내용은 받는 PC의 키로만 열리며 보낸 PC의 서명이
  있어 바꾸면 거부됩니다. 다만 중계 서버는 자료를 늦추거나, 버리거나, 옛 것을 다시 줄 수 있습니다(옛 것은 받는 쪽이
  순번으로 거절합니다).

## 비밀번호와 잠금

- 다섯 번까지는 바로, 그 뒤로는 틀릴 때마다 기다리는 시간이 늘어납니다(최대 1시간).
- `admin.json` 이 없거나 깨졌는데 데이터가 남아 있으면 모든 기능이 거부됩니다. 처음부터 다시 하려면 데이터 폴더를
  지우고, 등록한 PC를 다시 등록합니다.
- 솔직히 말하면, 이 PC의 파일을 마음대로 다룰 수 있는 사람은 중계 서버 데이터를 지울 수 있습니다. 비밀번호는 화면과
  명령을 지키는 것입니다.
