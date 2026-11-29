# Swimtab.ru — история сетевого инцидента и инструкция по повторной диагностике

**Период:** 28–29.11.2026. **Статус:** первоначальная причина периодических сетевых сбоев не доказана; реализован обход через Yandex Cloud CDN, успешно проверенный с VPS и компьютера. Долговременный эффект для всех пользователей ещё не подтверждён.

Документ составлен по переписке расследования, результатам команд и журналам, доступным на момент составления. Не все первичные журналы прежних сеансов доступны. Команды ниже разделены на ранее подтверждённые и рекомендуемые для следующего инцидента. Пароли, приватные ключи и адреса клиентов намеренно не включены.

## 1. Исходная инфраструктура

- Spaceweb VPS, Ubuntu 24.04.3 LTS, Linux 6.8.0-149-generic, интерфейс `ens3`.
- IPv4 `80.93.61.83`, IPv6 `2a02:408:7722:54:80:93:61:83`.
- `/opt/traefik/` — Traefik; `/opt/traefik/acme.json` смонтирован в `/letsencrypt/acme.json`; Docker socket смонтирован в Traefik.
- `/root/file-share-traefik/docker-compose.yml` — проект `file-share`; контейнер `file-share-http` (Nginx, порт 80 внутри Docker), сеть `proxy` и `live-internal`; сервис `file-share` в Traefik.
- `/root/file-share-traefik/data` — опубликованные файлы; `/root/file-share-traefik/nginx/default.conf` — Nginx. Контейнеры FTP, live, catalog, отдельные тома live-data/catalog-data.
- FTP: `file-share-ftp`, host network, TCP 21, пассивные TCP 40000–40019; исходный адрес FTP PASV — IPv4 VPS. CDN не проксирует FTP.
- На VPS размещаются и другие сайты, поэтому не удалять общее ACME-хранилище, не перезапускать все контейнеры и не менять сетевую конфигурацию без необходимости.

## 2. Хронология и факты

### 28 ноября: проверка DNS и общей инфраструктуры

Периодические проблемы доступа наблюдались у сайтов на одном VPS, в том числе admin.sportcommission.ru. Массовая проверка 15 доменов через 8 DNS дала 105 успешных ответов и 15 тайм-аутов. Все полученные ответы были корректны. `1.0.0.1` не отвечал по UDP/53 с VPS; TCP/53 работал (google.com 12 мс, admin.sportcommission.ru 16 мс), ping без потерь. Пересоздание Traefik не устранило аномалию. Счётчики ens3, virtio_net, conntrack и ошибки ядра явной неисправности не показали. Журнал Traefik был около 5 ГБ, без ротации на тот момент. Не доказано, что UDP-проблема связана с входящими HTTPS/SSH-сбоями; состояние ротации сейчас необходимо проверить.

### 29 ноября: анализ нестабильного доступа

Симптомы: ERR_TIMED_OUT, ERR_NETWORK_CHANGED, зависания/необновляющиеся страницы, жалобы нескольких пользователей, периодические разрывы PuTTY. Прямой и обычный HTTPS в удачных тестах работали: normal 146,803 мс, direct 88,247 мс; в иных тестах около 39–147 мс. DNS до переключения согласован, IP 80.93.61.83. Эти успешные выборки не исключают периодического сбоя.

- В выборке 3062 запросов: 8 HTTP 499 (клиентское соединение прервано), 1 HTTP 502, p95 268 мс. Не установлено, что оставшиеся запросы все имели код 200.
- Отдельные передачи ~450 КБ занимали 55 и 93 с. Нельзя по одной длительности установить источник задержки: передача тела и противодавление клиента тоже влияют на времена прокси.
- Conntrack ~830 из 262144, переполнения очередей не наблюдалось. Явных ошибок интерфейса не выявлено. Было около 2 ГБ доступной RAM, использовалось около 1,3 из 2 ГБ swap, активная подкачка не выглядела критической.
- В одном 15-секундном замере повторные передачи TCP выросли на 267, в том числе SYN/SYN-ACK на 19. В другом минутном замере: порядка 1 повторной передачи на 1609 сегментов. Это общесерверные счётчики, а не статистика только Swimtab.
- В отдельных захватах фиксировались повторные FIN без ACK; в другой выборке SSH — retransmissions, spurious retransmissions, duplicate ACK, без наблюдавшихся RST/FIN. Речь о разных выборках, не противоречии.
- ntopng показывал SSH flow с повторными передачами 10/71 и оценками потерь 99/1 по направлениям интерфейса; это оценки анализатора, не доказанное число реально потерянных пакетов. Score SSH 160 связан в том числе с предложением старого шифра 3des-cbc и удалённым доступом; не является процентом потерь. HTTPS score 100 и TLS extension 51764 относились к sportcommission.ru, не к Swimtab. Не использовать эти score как доказательство сетевой аварии.
- Синхронное сопоставление неудачного Windows curl и полного временного интервала захвата на VPS до конца не завершено. Это главный недостающий диагностический эксперимент.

### 29 ноября: установленные инструменты

Установлены tcpdump, tshark, ntopng 7.0 Community, Redis, BCC tools, bpftrace, mtr, sysstat, ethtool; jq доступен. Запущены сбор трафика `network-capture`, наблюдение `net-drop`, `net-accept`, `net-retrans-v2`; первоначальный `net-retrans` на BCC не запустился из-за ошибки компиляции (BPF_CGROUP_UNIX_*). Замена на bpftrace с tracepoint `tcp:tcp_retransmit_skb` для IPv4 заработала. На момент расследования эти диагностические службы были transient systemd units. Постоянные unit-файлы и политика ограничения их журналов не были завершены. Текущее состояние после расследования неизвестно — проверить командами ниже.

### 29 ноября: переключение на CDN

Выбран обход проблем клиентского доступа через Yandex Cloud CDN, без дополнительного VPS.

1. Создан `origin.swimtab.ru` A -> 80.93.61.83. CDN использует HTTPS к origin, Host и SNI `origin.swimtab.ru`. Публичный домен `swimtab.ru`.
2. Изначально общий HTTPS-роутер `Host(swimtab.ru) || Host(origin.swimtab.ru)` обслуживал оба домена, но в ACME был только сертификат для swimtab.ru. Origin отдавал `TRAEFIK DEFAULT CERT`, curl error 60 self-signed. Nginx при этом отвечал на запросы.
3. HTTPS-роутеры разделены: `file-share` для swimtab.ru и `file-share-origin` для origin.swimtab.ru; оба ведут на service `file-share`, entrypoint `websecure`, TLS resolver `letsencrypt`. HTTP redirect router обслуживает оба домена. Команда `docker compose up -d --no-deps http` пересоздала только HTTP-контейнер. В 20:07 МСК подтверждены два отдельных ACME-сертификата и HTTP/2 200 для origin без отключения TLS-проверки.
4. Сертификат swimtab.ru извлечён из ACME и импортирован в Yandex Certificate Manager. В исходном файле был fullchain; поле сертификата принимало один leaf, поэтому цепочка отделена. Срок действия импортированного leaf до **15.01.2027 06:40:35 UTC**. Копия в Яндексе не продлевается автоматически вслед за Traefik. Временный `/root/swimtab-cert/` удалён после импорта. Секреты FTP/live были раскрыты в выводе compose и рекомендованы к ротации; выполнение не подтверждено. Возможное раскрытие фрагмента приватного ключа также отмечалось; ротация ключа не подтверждена.
5. CDN-адрес: `453c6bba115067ca.topology.gslb.yccdn.ru.`. Сначала CDN отдавал `*.yccdn.cloud.yandex.net`, затем применил импортированный сертификат. В 20:12 МСК curl через `--connect-to` получил `HTTP/2 200`, сертификат проверен, `cache-host: yccdn-mar-14`, размер главной страницы 12459 байт. С Windows принудительный запрос по тому же IP получил `HTTP/1.1 200`, `Cache-Host: yccdn-m9-12`. Это подтверждает работу обоих путей и различие обслуживших узлов, но не доказывает неизменность IP или доступность всем пользователям.
6. DNS-проверки с VPS (Яндекс 77.88.8.8, Google 8.8.8.8, Cloudflare 1.1.1.1, Quad9 9.9.9.9) вернули один A `188.72.112.1` с TTL 300 для CDN-имени. Spaceweb не позволяет CNAME на apex. Временно корневую A-запись заменили на 188.72.112.1 (TTL 600), origin оставили на 80.93.61.83. Перенос DNS-зоны в Яндекс отложен. На VPS обычный curl уже получил HTTP/2 200 через CDN в 20:17:56 МСК. В Windows в течение нескольких минут обычный DNS возвращал только SOA без A, curl error 6. Принудительный `--resolve` работал. Вероятно отрицательное кеширование, но одинаковые SOA/TTL при обращении к разным DNS с Windows могли также быть связаны с перехватом DNS или несогласованностью ответов; финальное восстановление обычного DNS не зафиксировано. Это новый инцидент после изменения записей, не доказательство причины первоначальных сбоев.
7. IP CDN не является подтверждённым выделенным постоянным адресом. Переход на ANAME в Yandex Cloud DNS обсуждался и отложен (штатная геобалансировка CDN может быть нарушена). Скрипты DNS Sync и Certificate Sync не созданы. Правила выборочного кеширования не внедрены; окончательные значения настроек CDN проверить в консоли. Не считать `Cache-Host` признаком cache HIT.

## 3. Схема на момент завершения

```
Посетитель -> swimtab.ru (A 188.72.112.1, Spaceweb DNS)
            -> Yandex Cloud CDN (TLS swimtab.ru)
            -> origin.swimtab.ru (A 80.93.61.83)
            -> Traefik (TLS origin.swimtab.ru)
            -> file-share-http / Nginx -> опубликованные файлы / live
FTP -> прямой VPS или отдельный FTP hostname -> file-share-ftp
```

Имя ftp.swimtab.ru предлагалось создать; его фактическое наличие не подтверждено. Если FTP-клиенты используют swimtab.ru, после смены A-записи они могут потерять доступ к FTP. Проверить настройки всех публикаций.

## 4. Быстрый порядок действий при следующей жалобе

1. Записать время с часовым поясом, точный URL, тип подключения/провайдера, ошибку и IP клиента (если пользователь согласен). Проверить другой сайт на том же VPS и SSH. Не перезапускать ничего до записи симптомов.
2. С компьютера выполнить три HTTPS-теста: обычный, принудительно через CDN, напрямую на VPS. Повторить на проблемном соединении в момент сбоя. Тест с VPS не заменяет клиентский тест.
3. Проверить DNS и сертификаты. Разделять ошибки разрешения, установки TCP, TLS и HTTP.
4. Одновременно посмотреть журналы Traefik, сохранить пакетный захват и счётчики, проверить состояние служб. Сопоставить по точному времени UTC.
5. Определить участок сбоя, только затем менять настройки. Не удалять журналы и не перезагружать сервер до сохранения данных.

### 4.1 Windows: сравнение маршрутов

PowerShell 5.1, команды на компьютере, а не в PuTTY:

```powershell
$f = 'ip=%{remote_ip} code=%{http_code} dns=%{time_namelookup} tcp=%{time_connect} tls=%{time_appconnect} ttfb=%{time_starttransfer} total=%{time_total}\n'
curl.exe --noproxy "*" --max-time 20 -sS -o NUL -w "NORMAL $f" https://swimtab.ru/
curl.exe --noproxy "*" --max-time 20 -sS -o NUL -w "CDN $f" --resolve swimtab.ru:443:188.72.112.1 https://swimtab.ru/
curl.exe --noproxy "*" --max-time 20 -sS -o NUL -w "DIRECT $f" --resolve swimtab.ru:443:80.93.61.83 https://swimtab.ru/
curl.exe --noproxy "*" -vI --max-time 20 https://origin.swimtab.ru/
```

IP CDN в примере относится к инциденту; при повторении сначала выяснить актуальный IP. `--resolve` сохраняет Host и SNI. `--noproxy "*"` исключает явный прокси curl, но не исключает VPN или прозрачный сетевой перехват. Для проверки медленного скачивания использовать GET конкретного файла, не только HEAD. Показатели curl — накопленные времена с начала запроса, а не длительности отдельных фаз.

```powershell
Resolve-DnsName swimtab.ru -Type A -Server ns1.spaceweb.ru -DnsOnly
Resolve-DnsName swimtab.ru -Type A -Server 1.1.1.1 -DnsOnly
nslookup -type=A swimtab.ru 8.8.8.8
Invoke-RestMethod 'https://dns.google/resolve?name=swimtab.ru&type=A' | ConvertTo-Json -Depth 5
Invoke-RestMethod 'https://cloudflare-dns.com/dns-query?name=swimtab.ru&type=A' -Headers @{Accept='application/dns-json'} | ConvertTo-Json -Depth 5
Test-NetConnection 80.93.61.83 -Port 443
Test-NetConnection 80.93.61.83 -Port 22
```

`Resolve-DnsName -No-Cache` не существует. В повышенном PowerShell `ipconfig /flushdns`; это очищает только локальный кеш. SOA в Authority без A требует проверки RCODE/ответов авторитетных серверов; уменьшающийся TTL может говорить об отрицательном кеше. Не считать одинаковые ответы разных IP с одного клиента независимой проверкой при возможном перехвате DNS. Hosts-файл — только временный локальный обход; удалить временную запись после проверки.

### 4.2 VPS: DNS и TLS

```bash
CDN=453c6bba115067ca.topology.gslb.yccdn.ru
for DNS in 77.88.8.8 8.8.8.8 1.1.1.1 9.9.9.9; do
  echo "=== $DNS ==="
  dig @"$DNS" "$CDN" A +noall +answer +time=3 +tries=1
  dig @"$DNS" swimtab.ru A +noall +comments +answer +authority +time=3 +tries=1
done
dig swimtab.ru NS +short
for NS in $(dig swimtab.ru NS +short); do
  dig @"$NS" swimtab.ru A +norecurse +noall +comments +answer +authority
  dig @"$NS" origin.swimtab.ru A +norecurse +noall +comments +answer +authority
  dig @"$NS" swimtab.ru AAAA +norecurse +noall +comments +answer +authority
done
dig @1.0.0.1 google.com A +time=3 +tries=1
dig @1.0.0.1 google.com A +tcp +time=3 +tries=1
curl -vI --max-time 20 https://swimtab.ru/
curl -vI --max-time 20 --connect-to "swimtab.ru:443:$CDN:443" https://swimtab.ru/
curl -vI --max-time 20 --resolve swimtab.ru:443:80.93.61.83 https://swimtab.ru/
curl -vI --max-time 20 --resolve origin.swimtab.ru:443:80.93.61.83 https://origin.swimtab.ru/
```

```bash
for D in swimtab.ru origin.swimtab.ru; do
  echo "=== $D ==="
  timeout 15 openssl s_client -connect "$D:443" -servername "$D" </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
done
jq -r '.[] | .Certificates[]? | select(.domain.main | contains("swimtab")) | .domain' /opt/traefik/acme.json
```

Не выводить содержимое ACME целиком: оно содержит приватные ключи. openssl x509 показывает поля сертификата, а curl без `-k` подтверждает доверие и имя.

## 5. Диагностические инструменты и применение

### 5.1 Проверить наличие и состояние

```bash
systemctl status network-capture ntopng redis-server net-drop net-accept net-retrans-v2 --no-pager
systemctl list-units --all 'network-capture*' 'net-*' 'ntopng*' 'redis*'
for U in network-capture net-drop net-accept net-retrans-v2 ntopng; do
  systemctl show "$U" -p LoadState -p ActiveState -p FragmentPath -p Transient -p ExecStart
 done
ls -lh /var/log/netcapture/
du -sh /var/log/netcapture/ /root/net-incident-20261129/ 2>/dev/null
journalctl --disk-usage
```

`ExecStart` позволяет восстановить точную команду установленной службы, если она ещё загружена. После reboot transient units могут исчезнуть. Не запускать дубликаты уже работающих сборщиков.

### 5.2 tcpdump — основной инструмент расследования

Был запущен через systemd-run; кольцо 20 файлов по 25 МБ (~500 МБ), snaplen 128, интерфейс ens3, TCP 80/443/22, ICMP и ICMPv6. Путь `/var/log/netcapture/traffic.pcap*`. Кольцо перезаписывается, поэтому сохранять нужный интервал сразу после сбоя. Известна папка материалов `/root/net-incident-20261129/`; точный список её файлов проверить на VPS.

Ранее применённая команда запуска (только если сбор не работает):

```bash
mkdir -p /var/log/netcapture
chmod 700 /var/log/netcapture
systemd-run --unit=network-capture /usr/bin/tcpdump -i ens3 -n -s 128 -U -C 25 -W 20 -Z root -w /var/log/netcapture/traffic.pcap 'tcp port 443 or tcp port 80 or tcp port 22 or icmp or icmp6'
```

```bash
systemctl status network-capture --no-pager
journalctl -u network-capture --since '30 minutes ago' --no-pager
ls -lht /var/log/netcapture/
```

Синхронная проверка по IP проблемного клиента (заменить переменную):

```bash
CLIENT='IP_КЛИЕНТА'
timeout 90 tcpdump -ni ens3 -nn -tttt -s 128 "host $CLIENT and (tcp port 443 or tcp port 22)"
```

Параллельно клиент запускает direct curl и/или SSH. Для запроса через CDN VPS видит IP CDN, а не клиентский адрес на сетевом уровне; для такого запроса захватывать трафик origin и сверять время/HTTP-журналы. Не ожидать клиентский TCP SYN на VPS при обращении через CDN.

Сохранение отдельного захвата на момент жалобы (рекомендуемая команда):

```bash
umask 077
OUT="/root/net-incident-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OUT"
timeout 90 tcpdump -ni ens3 -s 128 -w "$OUT/repro.pcap" 'tcp port 443 or tcp port 22 or icmp or icmp6'
```

Для извлечения из существующего кольца сначала определить подходящий файл/время, например `traffic.pcap00`; не считать его всегда самым новым. Копирование активно записываемого файла может захватить неполную последнюю запись. Сохранить нужные файлы в закрытый каталог; исходное кольцо не останавливать без причины. PCAP может содержать IP, служебные данные и фрагменты незашифрованного HTTP; не публиковать целиком.

### 5.3 tshark — анализ PCAP

```bash
PCAP=/var/log/netcapture/traffic.pcap00
# Повторные передачи, потерянные сегменты по эвристике и duplicate ACK:
tshark -n -r "$PCAP" -Y 'tcp.analysis.retransmission || tcp.analysis.fast_retransmission || tcp.analysis.spurious_retransmission || tcp.analysis.lost_segment || tcp.analysis.duplicate_ack' -T fields -e frame.time -e ip.src -e tcp.srcport -e ip.dst -e tcp.dstport -e tcp.stream -e _ws.col.Info
# Закрытие и сброс соединений:
tshark -n -r "$PCAP" -Y 'tcp.flags.reset == 1 || tcp.flags.fin == 1' -T fields -e frame.time -e ip.src -e ip.dst -e tcp.stream -e _ws.col.Info
# SYN без ACK (начало соединений):
tshark -n -r "$PCAP" -Y 'tcp.flags.syn == 1 && tcp.flags.ack == 0' -T fields -e frame.time -e ip.src -e ip.dst -e tcp.dstport -e tcp.stream
# Конкретный TCP-поток (подставить номер из этого же файла):
tshark -n -r "$PCAP" -Y 'tcp.stream == 0'
```

Метки Wireshark/tshark — эвристики. Частичный захват, ротация, offload и пропуски захвата могут искажать интерпретацию. Анализировать оба направления и сверять с клиентским захватом, если возможно.

### 5.4 ntopng 7.0 Community — визуальное наблюдение

Установлен ntopng с Redis. Конфигурация `/etc/ntopng/ntopng.conf`, интерфейс ens3, HTTP-порт 13000. Доступ организован через локальный SSH-туннель. Восстановленные настройки: `-i=ens3`, `-w=:13000`, `-W=0`, community, DNS mode 3, max flows 32768, max hosts 16384. Фактический адрес прослушивания проверить: не полагаться на запись `-w=:13000` как гарантию loopback.

```bash
systemctl status ntopng redis-server --no-pager
ss -lntp | grep -E ':13000|:6379'
journalctl -u ntopng -n 80 --no-pager
redis-cli ping
```

PuTTY: Connection → SSH → Tunnels, Source port 13000, Destination `127.0.0.1:13000`, Local → Add; открыть SSH. Альтернатива Windows OpenSSH (если установлен): `ssh -N -L 13000:127.0.0.1:13000 root@80.93.61.83` (при наличии подходящего SSH-ключа). Открыть `http://127.0.0.1:13000`. Не открывать административный интерфейс и Redis в интернет. Проверить bind/firewall.

В ntopng: Interface ens3 → Flows/Hosts → фильтр по клиентскому IP или порту 22/443 → смотреть длительность, bytes, retransmissions, направление потерь, RTT. При CDN сетевые потоки идут между VPS и CDN. Score — оценка аномалий безопасности, не доказательство packet loss.

### 5.5 BCC / bpftrace — события TCP на самом VPS

Службы `net-drop` (tcpdrop), `net-accept` (tcpaccept) работали; `net-retrans` не запустилась из-за несовместимости BCC/заголовков, заменена `net-retrans-v2` на bpftrace. Полные исторические аргументы всех BCC команд не восстановлены; получать из `systemctl show ... -p ExecStart`. Не запускать одновременно повторные экземпляры без необходимости.

```bash
for U in net-drop net-accept net-retrans-v2; do
  systemctl status "$U" --no-pager
  journalctl -u "$U" --since '30 minutes ago' --no-pager -n 100
done
journalctl -u net-retrans-v2 -f
```

Проверка доступных инструментов и полей tracepoint:

```bash
command -v tcpdrop-bpfcc tcpaccept-bpfcc tcpretrans-bpfcc bpftrace
bpftrace -lv 'tracepoint:tcp:tcp_retransmit_skb'
```

Минимальный дополнительный тест, не точная историческая строка запуска:

```bash
timeout 30 bpftrace -e 'tracepoint:tcp:tcp_retransmit_skb /args->family == 2/ { @[comm] = count(); }'
```

Этот тест показывает локальные IPv4 TCP retransmit события по comm, не адрес потери на маршруте. Для перезапуска исторической службы использовать её ExecStart, если сохранился; если исчез — сначала проверить поля tracepoint текущего ядра. tcpaccept показывает установленные/принятые локальные соединения, tcpdrop — наблюдаемые локальные причины drop, не все потери в интернете.

### 5.6 mtr — исследование маршрутов

```bash
mtr -n -r -w -c 50 1.0.0.1
mtr -n -r -w -c 50 -T -P 443 188.72.112.1
# Из проблемной сети с Linux/WSL — до VPS, если инструмент доступен:
# mtr -n -r -w -c 50 -T -P 443 80.93.61.83
```

С Windows дополнительно `tracert -d 80.93.61.83` и `pathping -n 80.93.61.83`. Маршруты с VPS и клиента могут быть асимметричными. Потери на промежуточном hop при отсутствии потерь на последующих не доказывают неисправность: ICMP может ограничиваться. WSL, VPN и хост Windows могут идти разными путями.

### 5.7 sysstat, ethtool, ядро и conntrack

```bash
date -Is; date -u -Is; uptime
free -h; vmstat 1 10; df -h
ip -s link show ens3
ethtool -S ens3
ss -s
ss -lntp | grep -E ':(22|80|443)\b'
sysctl net.netfilter.nf_conntrack_count net.netfilter.nf_conntrack_max
nstat -az | grep -E 'TcpRetransSegs|TCPSynRetrans|ListenOverflows|ListenDrops|TCPTimeouts|TCPBacklogDrop'
sar -n DEV,EDEV,TCP,ETCP 1 10
journalctl -k --since '30 minutes ago' --no-pager | grep -Ei 'net|virtio|drop|oom|watchdog|conntrack'
docker stats --no-stream
```

Для сравнения счётчиков до/после (не обнуляет их):

```bash
for i in 1 2; do
  date -Is
  nstat -az | grep -E 'TcpOutSegs|TcpRetransSegs|TCPSynRetrans|ListenOverflows|ListenDrops|TCPTimeouts'
  [ "$i" = 1 ] && sleep 60
 done
```

Считать дельту за интервал, не абсолютные значения со старта ядра. Проверять `si/so` в vmstat, available RAM, iowait, CPU steal; заполненный swap сам по себе не доказывает нагрузку. Учитывать, что `ethtool -S` на виртуальном интерфейсе показывает только доступные гостевой ОС счётчики, не состояние гипервизора и коммутаторов Spaceweb.

### 5.8 Traefik / Docker / Nginx

```bash
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
docker inspect file-share-http --format '{{json .Config.Labels}}' | jq
cd /root/file-share-traefik
docker compose config -q
docker logs --since 15m traefik 2>&1 | grep -v '"RequestHost"' | grep -Ei 'acme|certificate|challenge|error|swimtab'
docker logs --since 15m traefik 2>&1 | jq -Rc 'fromjson? | select(.RequestHost=="swimtab.ru" or .RequestHost=="origin.swimtab.ru") | {StartUTC,RequestHost,RequestMethod,RequestPath,DownstreamStatus,OriginStatus,Duration,OriginDuration,ClientHost,RouterName}'
```

Поля Duration/OriginDuration в JSON access log Traefik — наносекунды; для миллисекунд делить на 1 000 000. Статус 499 обычно означает прекращение клиентского запроса, 502 — ошибку связи/ответа upstream; конкретную причину искать по логам. `docker compose config` без `-q` может вывести пароли, поэтому не отправлять полный вывод без редактирования. Для проверки файлов журналов:

```bash
docker inspect traefik --format '{{.LogPath}} {{json .HostConfig.LogConfig}}'
ls -lh "$(docker inspect traefik --format '{{.LogPath}}')"
```

Не обнулять журналы вручную во время диагностики. Ротацию Docker log настраивать отдельно; применение может требовать пересоздания контейнера. Последствия для других проектов учитывать.

## 6. Интерпретация результатов и локализация проблемы

| Наблюдение | Возможная локализация / следующий шаг |
|---|---|
| Обычный curl error 6, оба --resolve работают | DNS клиента, кеш, DNS interception; проверить DoH и авторитетные NS |
| CDN HTTPS работает, direct VPS не работает | Проблема прямого пути к VPS возможна; сравнить пакетный захват и клиентскую сеть |
| Direct работает, CDN не работает | Проверить CDN-ресурс, сертификат, origin, биллинг, CDN-заголовки и ошибки |
| Оба маршрута не работают, origin также недоступен | Проверить VPS, Traefik, Nginx, сетевые счётчики; это ещё не доказательство сбоя хостера |
| Клиент послал SYN, его нет в полном синхронном VPS PCAP | Возможна потеря по пути до VPS, фильтрация или ошибочный фильтр захвата; нужен клиентский захват |
| SYN пришёл, SYN-ACK не отправлен | Проверить локальный firewall, очередь listen, сокеты и сетевой стек |
| SYN-ACK отправлен, ACK не получен | Возможна проблема обратного пути или клиента; по одному захвату точное место не определяется |
| TCP установлен, TLS error 60 | Проверять сертификат, SNI, цепочку доверия и срок |
| TLS успешно, HTTP 502/504 | Проверять upstream, тайм-ауты и журналы Traefik/Nginx/CDN |
| SSH рвётся одновременно с несколькими сайтами | Проблема общих сетевых компонентов вероятнее, но требует доказательства |
| HTTP 200 с cache-host | Запрос обслужен CDN; это не обязательно попадание в кеш и не гарантия актуальности live-данных |

Коды curl: 6 — не разрешилось имя; 7 — не удалось подключиться; 28 — тайм-аут; 35 — ошибка SSL/TLS-соединения; 60 — проблема проверки сертификата. При 28 смотреть, какая фаза не завершилась. HTTP 200 HEAD не подтверждает быструю загрузку крупных файлов и всего интерфейса.

## 7. Что делать, если CDN ломается

- Проверить актуальный CDN IP через GSLB-имя, сертификат и обычный/принудительный запрос. Не считать старый IP постоянным.
- Проверить origin напрямую через HTTPS, состояние Cloud CDN, оплату, Host/SNI. При ошибке сертификата на CDN сравнить даты с Certificate Manager; при ошибке origin — ACME Traefik.
- Если CDN недоступен, а прямой маршрут на VPS подтверждённо работает, аварийный возврат: A swimtab.ru -> 80.93.61.83, origin не менять. Это ручной rollback, а не автоматический failover; DNS TTL/отрицательный кеш задержат восстановление. Сначала проверить прямой TLS для swimtab.ru; по мере истечения импортированного/исходного сертификата этот тест особенно важен.
- При прямом пути проблемы исходной сети могут вернуться. Не удалять CDN и origin при кратковременном инциденте.
- Если оба пути не работают, сначала локализовать отказ. Не переключать IP вслепую.

## 8. Не выполнено / отложено

- Доказать причину первичных сетевых сбоев синхронным захватом клиент + VPS и при необходимости передать данные Spaceweb.
- Проверить доступность сайта у первоначально пострадавших пользователей после CDN; убедиться, что обычный DNS Windows восстановился.
- Подтвердить постоянство/поддерживаемость IP CDN или решить вопрос корневого DNS: сейчас временная A-запись; перенос в Cloud DNS с ANAME обсуждался и отложен, штатная геобалансировка не гарантируется.
- Убедиться, что FTP работает через прямой адрес, не через основной домен. Проверить актуальность live-данных, не кешировать авторизацию/админку и динамические результаты; выборочные правила CDN не подтверждены.
- Синхронизация сертификатов не реализована. Импортированный сертификат CDN истекает 15.01.2027; продлить/заменить до этой даты. Отдельный origin автоматически управляется Traefik при работающем ACME. После переключения apex на CDN продление сертификата swimtab.ru в Traefik может потребовать корректного проксирования HTTP-01 или отдельного DNS-01 (способ ACME текущего resolver проверить); нельзя считать его гарантированным. Проверить обе стороны заранее.
- Постоянные systemd units для диагностических сборщиков и контроль объёма journald/Docker logs не завершены. Проверить наличие ротации Traefik.
- Проверить/сменить раскрытые FTP/live пароли и при необходимости приватный ключ сертификата. Не выводить `acme.json` целиком, не отправлять секреты в переписку.
- Перенос CDN/Certificate Manager между каталогами Yandex Cloud обсуждался, не выполнен; не является необходимым для текущего обхода.

## 9. Пакет доказательств для Spaceweb при повторении

Передать: UTC-интервал, домены, IPv4 VPS, IP/провайдер клиента при согласии, клиентский curl с разбивкой времени и кодом, сопоставленный PCAP/выдержку SYN/SYN-ACK/ACK, mtr с конечными потерями, дельты TCP и интерфейсных счётчиков, журналы конкретных запросов, одновременные SSH-сбои. Отдельно описать подтверждённый UDP/53 timeout на 1.0.0.1 при рабочем TCP/53. Попросить проверить сетевой путь, гипервизор/vNIC, фильтрацию, потери и инфраструктуру за указанный интервал. Не утверждать, что виноват Spaceweb, пока подтверждения нет. Перед отправкой удалить секреты и посторонние персональные данные.

## 10. Итог

Сайт и VPS не демонстрировали постоянной неисправности. Основная гипотеза — периодическая деградация сетевой доступности на прямом пути к VPS или в общих сетевых компонентах; точное место отказа не установлено. Yandex Cloud CDN дал рабочий альтернативный путь; HTTP 200 и валидный TLS подтверждены на VPS и Windows. Однако перенос публичного DNS породил временную отдельную проблему DNS, а долгосрочный результат внедрения CDN не измерен. При повторении начинать с сравнения трёх маршрутов и синхронного сбора данных, а не с перезапуска инфраструктуры.
