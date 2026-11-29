# Swimtab.ru — полное досье сетевого инцидента и инструкция по повторной диагностике (редакция 2)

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
- Conntrack в отдельных выборках 374, 486, около 830 и 1868 из 262144, переполнения очередей не наблюдалось. Явных ошибок интерфейса не выявлено. Было около 2 ГБ доступной RAM, использовалось около 1,3 из 2 ГБ swap, активная подкачка не выглядела критической.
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

Службы `net-drop` (tcpdrop), `net-accept` (tcpaccept) работали; `net-retrans` не запустилась из-за несовместимости BCC/заголовков, заменена `net-retrans-v2` на bpftrace. Точные исторические команды BCC и рабочий скрипт bpftrace восстановлены из терминальных журналов; см. раздел 13. Фактическое текущее состояние проверять через `systemctl show ... -p ExecStart`. Не запускать одновременно повторные экземпляры без необходимости.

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

| Наблюдение                                                                       | Возможная локализация / следующий шаг                                                                                                          |
| ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Обычный curl error 6, оба --resolve работают                             | DNS клиента, кеш, DNS interception; проверить DoH и авторитетные NS                                                                            |
| CDN HTTPS работает, direct VPS не работает                               | Проблема прямого пути к VPS возможна; сравнить пакетный захват и клиентскую сеть                              |
| Direct работает, CDN не работает                                         | Проверить CDN-ресурс, сертификат, origin, биллинг, CDN-заголовки и ошибки                                                      |
| Оба маршрута не работают, origin также недоступен      | Проверить VPS, Traefik, Nginx, сетевые счётчики; это ещё не доказательство сбоя хостера                               |
| Клиент послал SYN, его нет в полном синхронном VPS PCAP | Возможна потеря по пути до VPS, фильтрация или ошибочный фильтр захвата; нужен клиентский захват |
| SYN пришёл, SYN-ACK не отправлен                                          | Проверить локальный firewall, очередь listen, сокеты и сетевой стек                                                                 |
| SYN-ACK отправлен, ACK не получен                                        | Возможна проблема обратного пути или клиента; по одному захвату точное место не определяется    |
| TCP установлен, TLS error 60                                                     | Проверять сертификат, SNI, цепочку доверия и срок                                                                                        |
| TLS успешно, HTTP 502/504                                                           | Проверять upstream, тайм-ауты и журналы Traefik/Nginx/CDN                                                                                             |
| SSH рвётся одновременно с несколькими сайтами         | Проблема общих сетевых компонентов вероятнее, но требует доказательства                                         |
| HTTP 200 с cache-host                                                                     | Запрос обслужен CDN; это не обязательно попадание в кеш и не гарантия актуальности live-данных         |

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

---

# Часть II. Подробная реконструкция расследования по эпизодам и первичным материалам

В этой части разбор организован не по перечню программ, а по конкретным ситуациям: что заставило проверить очередной уровень, какая команда выполнялась, что вернула, как интерпретировался результат, какое действие последовало. Данные старых чатов, восстановленные из их итогов, обозначены как исторические сведения; новые примеры команд, которых нет в сохранившемся терминале, — как рекомендуемые. Не считать их ранее выполненными. Время серверных журналов `journalctl` в этой истории — МСК, JSON Traefik — UTC; разница три часа.

## 11. Первый инцидент (28 ноября): admin.sportcommission.ru

### 11.1. Сайт не открывается, Resolve-DnsName неожиданно помогает

Пользователь сообщил, что остальные сайты открываются, а отдельный сайт на данном VPS внезапно перестаёт загружаться. Эффект повторялся у разных пользователей. После `Resolve-DnsName admin.sportcommission.ru` на Windows сайт снова открывался; ответ A: `80.93.61.83`, TTL 508. Иногда помогал перезапуск браузера. Это наблюдение, а не доказательство, что именно команда исправила отказ: за время выполнения команды могла восстановиться сеть, сработать новый TCP-сеанс, измениться состояние кеша браузера или резолвера.

Проверяли: правильность A, наличие AAAA и HTTPS-записей, возможность несовпадения ответов DNS, DNSSEC, делегацию, доступ к веб-серверу при обходе DNS. В исторических итогах упомянуты ответы HTTPS RR `NOERROR` без записей; локальные запросы DS/DNSKEY `SERVFAIL` за 0 мс; `dig +trace` показал IPv6 timeout до корневого адреса `2001:7fd::1`, но дошёл до A `80.93.61.83`. Отсутствующая HTTPS RR сама по себе штатна; локальный SERVFAIL при запросе DNSSEC не означает неисправный DNSSEC домена без независимого подтверждения. IPv6 timeout на одном шаге trace не означает неисправность IPv4 сайта.

Повторяемая проверка (пример, не дословный исторический скрипт):

```bash
D=admin.sportcommission.ru
for TYPE in A AAAA HTTPS; do
  dig "$D" "$TYPE" +noall +comments +answer +authority
  dig @8.8.8.8 "$D" "$TYPE" +noall +comments +answer +authority
done
dig sportcommission.ru DS +dnssec
dig sportcommission.ru DNSKEY +dnssec
dig +trace "$D" A
curl --noproxy '*' -vI --max-time 20 "https://$D/"
curl --noproxy '*' -vI --max-time 20 --resolve "$D:443:80.93.61.83" "https://$D/"
```

### 11.2. Массовый опрос DNS

Историческая матрица: 15 доменов × 8 резолверов. Список DNS: Google `8.8.8.8`, `8.8.4.4`; Cloudflare `1.1.1.1`, `1.0.0.1`; Яндекс `77.88.8.8`, `77.88.8.1`; Quad9 `9.9.9.9`; OpenDNS `208.67.222.222`. Итог из прежнего расследования — 105 корректных ответов, 15 тайм-аутов; точный первоначальный список 15 доменов в доступных сырых файлах не восстановлен. Не подменять его выдуманным списком. Воспроизведение матрицы с актуальными доменами (можно расширить):

```bash
DOMAINS=(admin.sportcommission.ru sportcommission.ru api.sportcommission.ru swimtab.ru)
RESOLVERS=(8.8.8.8 8.8.4.4 1.1.1.1 1.0.0.1 77.88.8.8 77.88.8.1 9.9.9.9 208.67.222.222)
for D in "${DOMAINS[@]}"; do
  for R in "${RESOLVERS[@]}"; do
    printf '\n=== %s %s %s ===\n' "$(date -Is)" "$D" "$R"
    dig @"$R" "$D" A +time=3 +tries=1 +noall +comments +answer +authority
  done
done
```

Сейчас не ожидать для всех доменов одного IP: `swimtab.ru` переведён на CDN. Не считать все 15 тайм-аутов 15 отказами сайта: это были запросы к DNS, не веб-трафик.

### 11.3. UDP против TCP: изоляция проблемы 1.0.0.1

Из предыдущей истории: `dig @1.0.0.1 ...` по UDP не отвечал, но TCP-запросы в отдельном тесте возвращали ответ (12 и 16 мс). ICMP ping не показывал потерь. В иных попытках отмечались и тайм-ауты TCP; результаты относятся к разным замерам, не к постоянному состоянию. Перезапуск Traefik через `cd /opt/traefik; docker compose up -d --force-recreate` не решил проблему исходящего DNS. Это полезная отрицательная проверка: Traefik обрабатывает входящий HTTP, а не исходящий UDP/53 хоста.

```bash
for R in 1.0.0.1 1.1.1.1 8.8.8.8; do
  ping -c 3 "$R"
  dig @"$R" google.com A +time=3 +tries=1
  dig @"$R" google.com A +tcp +time=3 +tries=1
done
# При повторении: в другом терминале, на короткое время
sudo timeout 45 tcpdump -ni ens3 -tttt 'host 1.0.0.1 and (port 53 or icmp)'
```

Если UDP выходит, ответа нет, а TCP отвечает — проблема UDP-пути, фильтрации или самого резолвера вероятнее, чем поломка HTTPS. Однако это отдельное направление соединения; массовые сбои входящего HTTPS таким тестом не объясняются автоматически. Для доказательства DNS как причины конкретного браузерного отказа нужен одновременно неудачный обычный запрос, успешный `--resolve`, DNS-результат и клиентский/серверный захват.

### 11.4. Проверки приложений и хоста

Исторические сведения: Traefik 3.7.5, HTTPS/TLS1.3, HTTP/1.1 и HTTP/2 работали в удачных тестах; upstream админки был доступен на порту 80, в Docker использовался адрес `172.19.0.6` (адрес динамический). Проверяли `nextjs-app`, `fastapi`, ресурсы контейнеров, журналы, DNS, интерфейс и conntrack. Ранее короткий tcpdump содержал 1491 пакет, 0 drops by kernel для самого захвата, встречались RST. Ноль потерь захвата — не ноль потерь сети. Конкретный RST нельзя отнести к проблемному запросу без 4-tuple и времени.

Накопленные TCP-счётчики из исторического отчёта: resets 259527, retransmissions 362011, timeouts 393643, SYN retransmissions 327624, checksum errors 8263, ListenDrops 43. Указанные числа не являются числом жалоб и не являются процентом потерь. Поздние счётчики приведены в разделе 14. Отдельно заметили 5 ГБ журналов Traefik. Факт настройки ротации после этого не подтверждён.

## 12. 29 ноября до установки мониторинга: Swimtab и автообновление

### 12.1. Страница открывается, но не обновляется; ERR_NETWORK_CHANGED

На старой странице были случаи задержки обновления или долгой загрузки при ручном refresh. Упоминался интервал автоматического обновления 120 секунд; не были обнаружены явные заголовки Cache-Control или ограничения ожидания запроса в исследованном фрагменте. По скриншоту зафиксирован `ERR_NETWORK_CHANGED`. Это сообщение браузера об изменении состояния сети, а не HTTP-код сервера. Не сводить его к ошибке Nginx или DNS без проверки.

Существуют разные режимы отказа: (а) браузер вообще не устанавливает соединение; (б) HTTP 200, но загрузка тела медленная; (в) HTML или данные не меняются; (г) автообновление не запускается или предыдущий запрос завис. Они требуют разных проверок. Для (в) и (г) нужно сопоставить реальный опубликованный файл, ETag/Last-Modified, Cache-Control, код обновления страницы, статус/время запроса в DevTools Network; CDN добавляет ещё один уровень кеширования.

Восстановленные значения Windows curl, до CDN: обычный `80.93.61.83 code=200 dns=0.017758 total=0.146803`, direct `code=200 dns=0.000035 total=0.088247`. Оба успешны, поэтому этот опыт не доказывает проблему DNS, хотя разница в фазе разрешения была ожидаема. Позднее выполнялись пять последовательных тестов normal/direct с разбивкой DNS, TCP, TLS, first byte, total. Точный старый вывод каждой итерации недоступен; повторяемый вариант:

```powershell
$f = 'ip=%{remote_ip} code=%{http_code} dns=%{time_namelookup} tcp=%{time_connect} tls=%{time_appconnect} first=%{time_starttransfer} total=%{time_total} bytes=%{size_download}\n'
1..5 | ForEach-Object {
  Get-Date -Format o
  curl.exe --noproxy '*' --connect-timeout 5 --max-time 15 -sS -o NUL -w "NORMAL $f" https://swimtab.ru/
  curl.exe --noproxy '*' --connect-timeout 5 --max-time 15 -sS -o NUL -w "DIRECT $f" --resolve swimtab.ru:443:80.93.61.83 https://swimtab.ru/
  Start-Sleep -Seconds 2
}
```

Сейчас NORMAL ведёт через CDN, а DIRECT — напрямую на прежний VPS; это уже другое сравнение, не буквальное повторение старой конфигурации.

### 12.2. Разбор 3062 запросов и подозрение на upstream

Из прежнего расследования: выборка Traefik за 30 минут — 3062 запроса, 8×499, 1×502, p95 268 мс, 4 запроса дольше 2 секунд, максимум 10,17 с. Nginx был запущен в 13:10:38 МСК, а самый длинный запрос в этой выборке относился к 13:10:09. Поэтому нельзя приписывать самый длинный запрос новому состоянию Nginx после запуска. Отдельные более поздние наблюдения (55/93 с на файлах ~450 КБ) не относятся к этой же выборке. Сравнивали OriginDuration и Duration, искали ошибки Traefik, логи Nginx и `default.conf`, проверяли пути `/var/log/nginx`, `/var/log/apache2`, `/var/log/httpd`, `$HOME/logs`, `$HOME/log`. Наличие каждого из этих каталогов не подтверждено. Для Docker использовать его фактические журналы.

Рекомендуемое воспроизведение статистики (не исторический скрипт):

```bash
umask 077
OUT=/tmp/swimtab-access.jsonl
docker logs --since 30m traefik 2>&1 | jq -Rc 'fromjson? | select(.RequestHost=="swimtab.ru" or .RequestHost=="origin.swimtab.ru")' > "$OUT"
python3 - "$OUT" <<'PYLOG'
import sys,json,collections,math
rows=[json.loads(l) for l in open(sys.argv[1]) if l.strip()]
d=[r['Duration']/1e6 for r in rows if isinstance(r.get('Duration'),(int,float))]
print('requests',len(rows),'status',dict(collections.Counter(r.get('DownstreamStatus') for r in rows)))
if d:
 d.sort(); print('p95 ms',d[math.ceil(len(d)*.95)-1],'max ms',d[-1],'>2s',sum(x>2000 for x in d))
for r in sorted(rows,key=lambda x:x.get('Duration',0),reverse=True)[:15]:
 print(r.get('StartUTC'),r.get('RequestPath'),r.get('DownstreamStatus'),r.get('OriginStatus'),r.get('Duration',0)/1e6,r.get('OriginDuration',0)/1e6)
PYLOG
```

Сверять часы и даты. В этой статистике каждый HTTP-запрос — не уникальный посетитель. 499 не обязательно неисправность сервера: например, переход пользователя на другую страницу или отмена загрузки. OriginDuration включает работу upstream и особенности обмена данными; по нему одному нельзя локализовать задержку до конкретного кода приложения.

### 12.3. Зависание SSH изменило направление расследования

Пользователь отдельно заметил, что PuTTY часто обрывается. Это важный независимый протокол — порт 22, вне HTTP Traefik/Nginx. Было решено не ограничиваться сайтом, а записать пакеты и мониторить TCP на ядре. В PuTTY одновременно выводилось `Error writing session log (raw mode) to file: putty.log`. Это ошибка записи локального журнала; не доказательство обрыва сетевого соединения. Для будущих событий настроить доступный каталог локальных логов PuTTY и фиксировать сообщения разрыва отдельно.

## 13. Как именно устанавливали и запускали инструменты 29 ноября

### 13.1. Wireshark / TShark и захват пакетов

На VPS установлен **TShark — консольная часть Wireshark**. В первичном логе есть выполненная команда `dpkg-reconfigure wireshark-common`. Это настройка возможностей захвата для непривилегированных пользователей, не установка отдельной службы. Какой ответ был выбран в диалоге, не сохранилось; захват выполнялся root. Наличие графического Wireshark на клиентском ПК и установленного Wireshark extcap/SSH capture не подтверждено. `dumpcap` следует проверить, а не объявлять отдельным ранее настроенным сборщиком.

```bash
dpkg-query -W -f='${Package}: ${Status}\n' tshark wireshark-common tcpdump
command -v tshark dumpcap capinfos mergecap editcap
getcap "$(command -v dumpcap)" 2>/dev/null
```

19:03:57 МСК запущен transient `network-capture` с PID 2791949. В 19:10 файл `traffic.pcap00` уже имел размер 6,4 МБ. Потребление tcpdump в статусе: 2,0 МБ RAM, peak 4,5 МБ. Запись покрывала 22/80/443 и ICMP/ICMPv6, но не весь DNS/FTP-трафик. Точная команда — в разделе 5.2.

### 13.2. Конкретная SSH-сессия: извлечение из кольца PCAP

Исторически была выбрана конкретная пара портов 22 ↔ 2424. IP клиента здесь заменён переменной, чтобы не распространять личный сетевой адрес. В остальном команды соответствуют терминальному логу:

```bash
CLIENT='IP_КЛИЕНТА'
mkdir -p -m 700 /root/net-incident-20261129
for f in /var/log/netcapture/traffic.pcap*; do
  tcpdump -nn -r "$f" \
    -w "/root/net-incident-20261129/$(basename "$f")" \
    "host $CLIENT and tcp port 22 and tcp port 2424"
done
for f in /root/net-incident-20261129/*.pcap*; do
  tshark -r "$f" \
    -Y 'tcp.analysis.retransmission || tcp.analysis.lost_segment || tcp.analysis.duplicate_ack || tcp.flags.reset == 1 || tcp.flags.fin == 1'
done | tail -100
for f in /root/net-incident-20261129/*.pcap*; do
  tshark -r "$f"
done | tail -60
```

Не перезаписывать старые файлы инцидента при новой диагностике; создать новый timestamp-каталог. Порт 2424 — старый ephemeral port, при следующем сеансе будет другой. Выяснить его через `ss -tnp` или захват SYN. Фильтр BPF выше проверяет оба порта независимо от направления.

Разбор конкретных кадров в исторической выборке (время относительное, секунды от начала PCAP; адрес клиента скрыт):

| Кадр   |             Время | Направление | Событие                                                     |
| ---------- | ---------------------: | ---------------------- | ------------------------------------------------------------------ |
| 18         |               3.001050 | VPS → клиент    | TCP Retransmission, Seq=1665, Len=112                              |
| 992        |             162.139721 | клиент → VPS    | TCP Spurious Retransmission, SSH encrypted                         |
| 993        |             162.139911 | VPS → клиент    | Duplicate ACK с SACK                                              |
| 994        |             162.225056 | VPS → клиент    | TCP Retransmission, Seq=103057, Len=304                            |
| 996        |             162.315062 | клиент → VPS    | Duplicate ACK, SACK                                                |
| 1080–1082 | 165.475852–165.657094 | оба                 | Spurious retransmission, Dup ACK, Retransmission                   |
| 1460/1466  |  179.803103/180.235126 | VPS → клиент    | повторные передачи, в том числе Len=1344 |
| 1669–1671 | 203.771055–203.771125 | оба                 | Spurious retransmission, Dup ACK                                   |
| 1687–1689 | 206.844088–206.860218 | оба                 | SSH-данные и последующий ACK                     |

То есть в этой записи были задержки/повторные передачи в обоих направлениях, но поток продолжал жить до конца доступного фрагмента. Не зафиксировано соответствующее завершение именно проблемного SSH-сеанса в показанной выборке. Это не доказательство сброса Spaceweb. Отметка `[Packet size limited during capture]` обусловлена snaplen 128, не является сетевой потерей. Сведения о повторных FIN без ACK относятся к другой ранней выборке, а не к этому SSH-потоку.

### 13.3. Графический Wireshark: как использовать сохранённые файлы в следующий раз

Это инструкция для будущего применения, а не утверждение, что все шаги уже были проделаны. Выгрузить выделенный PCAP по SCP/SFTP или WinSCP через существующий SSH, открывать локально в Wireshark. Не публиковать полный PCAP с клиентскими адресами. Например, при настроенном OpenSSH на Windows:

```powershell
scp root@80.93.61.83:/root/net-incident-20261129/traffic.pcap00 .
```

В Wireshark: File → Open; фильтр `tcp.port == 22` (или `tcp.port == 443`); выбрать нужный кадр → Follow → TCP Stream; затем Statistics → Conversations → TCP для определения потока. В Analyze → Expert Information смотреть retransmissions, duplicate ACK, resets. В Statistics → TCP Stream Graphs — Time Sequence (Stevens) и Round Trip Time. Сверять фильтр, оба направления и время. Для HTTPS/SSH содержимое зашифровано, ключи не нужны для анализа SYN, ACK, FIN, RST, повторных передач и пауз.

| Display filter Wireshark / TShark            | Для чего                                                                                              |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `tcp.analysis.retransmission                 |                                                                                                              |
| `tcp.analysis.spurious_retransmission`     | Повтор уже подтверждённых сегментов по оценке анализатора |
| `tcp.analysis.duplicate_ack`               | Повторные ACK                                                                                       |
| `tcp.analysis.lost_segment`                | Предполагаемый пропуск сегмента                                                 |
| `tcp.analysis.zero_window`                 | Приёмное окно исчерпано                                                                 |
| `tcp.flags.syn == 1 && tcp.flags.ack == 0` | Начало соединения                                                                            |
| `tcp.flags.syn == 1 && tcp.flags.ack == 1` | SYN-ACK                                                                                                      |
| `tcp.flags.reset == 1`                     | RST                                                                                                          |
| `tcp.flags.fin == 1`                       | FIN                                                                                                          |
| `tcp.stream == 7`                          | Один поток (номер пример, зависит от файла)                                |
| `tls.handshake.type == 1`                  | ClientHello, если заголовки целиком попали в захват                         |

Для сопоставления двух файлов можно использовать `capinfos` (время и количество пакетов), `mergecap` (не заменяет синхронизацию часов) и `editcap` (ограничение временного интервала). Существующее кольцо 128 байт оптимизировано для TCP-метаданных; для диагностики DNS или TLS handshake нужен отдельный ограниченный захват с достаточным snaplen. Временно, только на нужный IP и порт, например `timeout 40 tcpdump -ni ens3 -s 0 -w /root/repro.pcap 'host IP_КЛИЕНТА and tcp port 443'`. Файл создавать с `umask 077`; не увеличивать постоянный сбор без необходимости.

### 13.4. Установка ntopng: почему сначала зависла и как вышли из ситуации

Изначально `dpkg-query` подтвердил `bpfcc-tools`, `ethtool`, `linux-headers-6.8.0-149-generic`, `mtr-tiny`, `sysstat`, `tshark`; `ntopng` и `redis-server` отсутствовали. Репозиторий ntop уже присутствовал: кандидат `7.0.261128-30240` из `https://packages.ntop.org/apt-stable/24.04`, Ubuntu universe предлагал 5.2.1. Запуск `/tmp/ntop-install.sh -s` породил `/usr/bin/ntop-installer`, а он остановился на интерактивном `whiptail --title Update Report --msgbox Nothing to update 12 80`. Это была не зависшая загрузка пакетов; процесс ожидал диалогового окна.

Исторические проверки:

```bash
ps -eo pid,etime,args | grep -E 'apt|dpkg|ntop-install|quick_install' | grep -v grep
dpkg --audit
ls -lh /tmp/ntop-install.sh
ps -eo pid,ppid,tty,stat,wchan:24,args | grep -E 'ntop-install|ntop-installer|whiptail|dialog|apt |dpkg ' | grep -v grep
apt-cache policy ntopng
ss -lntp | grep -E ':(3000|3001|6379)\b'
```

Процессы 2794928, 2796128, 2796942 были именно установщиком/диалогом, их завершили через `kill -TERM` после проверки. Эти PID исторические, никогда не использовать повторно без проверки. Порт 3000 уже был занят Docker proxy (IPv4 и IPv6), поэтому ntopng не должен автоматически занять его. Перед установкой сервис замаскировали, затем установили неинтерактивно в systemd, чтобы не зависеть от SSH:

```bash
# ИСТОРИЧЕСКАЯ команда, НЕ запускать на уже настроенном VPS
systemctl mask ntopng.service
systemd-run --unit=ntop-install \
  /usr/bin/env DEBIAN_FRONTEND=noninteractive \
  /usr/bin/apt-get install -y ntopng redis-server
journalctl -u ntop-install -f
```

Скачано 94,2 МБ; установились также `ntopng-data`, `ndpi 6.0.0-6218`, `pfring 9.4.0-11042`, `pfring-dkms 9.4.0.11042`, Redis 7.0.15 (Ubuntu patch 24.04.5), nmap и зависимости. DKMS собрал `pf_ring.ko.zst` для текущего ядра 6.8.0-149 и установленного 6.8.0-151; создан автозапуск `pf_ring.service`. Это реальные изменения системы, которые нужно учитывать при последующем обновлении ядра. Наличие модуля не доказывает, что ntopng фактически использовал PF_RING в данном запуске.

Позже ntopng работал на 127.0.0.1:13000 и Redis на 127.0.0.1:6379 / ::1:6379. Проверены `ss -lntp`, RAM/CPU. Точный блок создания конфигурации ntopng в первичном логе отсутствует, поэтому извлекать реальный `/etc/ntopng/ntopng.conf`, `systemctl cat ntopng`, а не заменять восстановленным примером. Для актуального состояния после reboot:

```bash
systemctl is-enabled ntopng redis-server pf_ring
systemctl status ntopng redis-server pf_ring --no-pager
dkms status
ss -lntp | grep -E ':(13000|6379|3000)\b'
```

### 13.5. События ядра: точные команды BCC и неудачная попытка

19:14:51 МСК созданы transient units. В статусе `net-drop` и `net-accept` работали, `net-retrans` завершилась с ошибкой через несколько секунд. Повторный `systemd-run --unit=net-retrans` вернул `Unit ... was already loaded or has a fragment file`. Это не новая ошибка TCP, а попытка создать уже существующий systemd unit.

```bash
# ИСТОРИЧЕСКИЕ команды; при восстановлении запускать только отсутствующие units
systemd-run --unit=net-retrans --setenv=PYTHONUNBUFFERED=1 /usr/sbin/tcpretrans-bpfcc
systemd-run --unit=net-drop --setenv=PYTHONUNBUFFERED=1 /usr/sbin/tcpdrop-bpfcc
systemd-run --unit=net-accept --setenv=PYTHONUNBUFFERED=1 /usr/sbin/tcpaccept-bpfcc
systemctl status net-retrans net-drop net-accept --no-pager
journalctl -u net-retrans -b --no-pager -o cat
ls -ld /lib/modules/$(uname -r)/build
```

`tcpretrans-bpfcc` выдавал `Failed to compile BPF module <text>` и ошибки перечислений `BPF_CGROUP_UNIX_*` при компиляции. Заголовки ядра были установлены, поэтому повторная установка пакета заголовков сама по себе не гарантировала исправления. Не пытались бесконечно пересоздавать BCC; заменили мониторинг на bpftrace. BCC tcpdrop и tcpaccept оставлены, так как они успешно стартовали.

В `net-drop` в 19:23:56 обнаружены события `CLOSE (FIN|ACK)` с цепочкой `kfree_skb_reason → sk_stream_kill_queues → inet_csk_destroy_sock → tcp_done → tcp_time_wait → tcp_fin` у соединений к контейнеру `172.19.0.10` (порт удалённой стороны 8080). Это похоже на освобождение буферов при закрытии TCP, а не доказательство отбрасывания входящего веб-пакета гипервизором. Поэтому нельзя считать все строки tcpdrop вредными сетевыми потерями. Сопоставлять flags, state, адреса, стек ядра и время жалобы.

### 13.6. Рабочий bpftrace — восстановлен дословно

```bash
apt install -y bpftrace
bpftrace -lv 'tracepoint:tcp:tcp_retransmit_skb'
```

Поля tracepoint: `skbaddr`, `skaddr`, `state`, `sport`, `dport`, `family`, `saddr[4]`, `daddr[4]`, `saddr_v6[16]`, `daddr_v6[16]`.

```bash
# ИСТОРИЧЕСКИЙ рабочий запуск; не дублировать уже запущенную службу
systemd-run --unit=net-retrans-v2 \
  /usr/bin/bpftrace -B line -e '
tracepoint:tcp:tcp_retransmit_skb
/args->family == 2/
{
  time("%H:%M:%S ");
  printf("%s:%d -> %s:%d\n",
    ntop(args->saddr), args->sport,
    ntop(args->daddr), args->dport);
}'
journalctl -u net-retrans-v2 -f -o cat
```

19:26:04 — внутренний поток Nginx `172.19.0.14:80 → 172.19.0.17:45242`; 19:26:15 — поток SSH с VPS:22 к клиенту; 19:26:16 и 19:26:17 — исходящий поток контейнера `172.19.0.5` к внешнему HTTPS. Служба ловит события IPv4 всех соответствующих локальных процессов/контейнеров, не только Swimtab. Вывод `Attaching 1 probe...` и реальные события подтверждают рабочий tracepoint. `Ctrl+C` остановил просмотр journalctl, а не саму службу. IPv6 в этом скрипте отфильтрован. Для поиска по конкретному порту:

```bash
journalctl -u net-retrans-v2 --since '10 minutes ago' -o cat | grep -E ':22 |:443 |:80 |:22$|:443$|:80$'
```

## 14. Детальный разбор системных счётчиков и безопасности

### 14.1. Точные снимки 19:15–19:26 МСК

| Проверка             | Исторические значения                                                           | Интерпретация                                                                                                            |
| ---------------------------- | --------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| ens3 RX/TX errors, dropped   | 0/0; RX 126056772, TX 64196637 пакетов в раннем снимке                          | Гостевой интерфейс не показывал явных потерь                                                   |
| ethtool queue drops/timeouts | rx_queue_0_drops=0, tx_queue_0_tx_timeouts=0                                                        | Не исключает внешнюю сеть                                                                                       |
| softnet_stat                 | один CPU имел 1 накопленный drop; третий столбец ненулевой | Нужны дельты, не считать абсолютные значения текущей перегрузкой              |
| conntrack                    | 1868 / 262144 затем 374 / 262144                                                               | Далеко от заполнения                                                                                                |
| TCP config                   | tcp_mtu_probing=0, congestion_control=cubic, somaxconn=4096                                         | Проверено, изменение не подтверждено                                                                  |
| Интерфейс           | MTU 1500, qdisc fq_codel, qlen 1000                                                                 | Не менять вслепую                                                                                                      |
| Offload                      | TSO/GSO/GRO off, rx-checksumming on, tx-checksumming on, rx-gro-hw on                               | Зафиксировано текущее состояние, причина переключения не восстановлена |
| ss -s                        | TCP 204, estab 15, closed 174, orphaned 1, timewait 18                                              | Мало активных соединений в данном снимке                                                           |
| CPU                          | 4 vCPU, средний idle 62.86%, steal 0%, iowait 0.71% в 5-секундном замере     | Временный пик был, устойчивое насыщение не показано                                       |
| RAM                          | 5.8 GiB всего, 1.7–2.0 GiB available                                                          | Не доказана нехватка памяти                                                                                   |
| Swap                         | 1.1–1.3 GiB из 2.0 GiB                                                                           | vmstat si/so преимущественно 0                                                                                         |

Накопленные значения позднего снимка: `TcpRetransSegs 365549`, `TcpExtTCPSynRetrans 328068`, `TcpExtTCPTimeouts 396381`, `TcpExtTCPLostRetransmit 20187`, `TcpExtTCPFastRetrans 626`, `TcpExtTCPAbortOnData 16620`, `TcpExtTCPAbortOnClose 3033`, `TcpExtTCPAbortOnTimeout 3123`, `TcpExtListenDrops 43`, `TcpExtListenOverflows 0`, `TcpExtTCPBacklogDrop 0`, `TcpExtTCPReqQFullDrop 0`, `TcpExtTCPAbortOnMemory 0`, `TcpExtTCPMTUPFail 0`. Эти счётчики накоплены за uptime, нельзя по ним вычислить уровень потерь для одного домена. `dmesg` показывал вход/выход ens3 в promiscuous mode во время нескольких захватов, что ожидаемо при tcpdump/мониторинге; это не физический link flap.

Точный исторический скрипт дельт, выполненный с 60-секундной паузой:

```bash
nstat -az > /tmp/net-before.txt
sleep 60
nstat -az > /tmp/net-after.txt
awk '
NR==FNR {old[$1]=$2; next}
$1 in old && $2>old[$1] {
    printf "%-35s +%d\n", $1, $2-old[$1]
}' /tmp/net-before.txt /tmp/net-after.txt | \
grep -Ei 'Retrans|Timeout|Drop|Abort|Fail|OutSegs'
```

Результат: `TcpOutSegs +1609`, `TcpRetransSegs +1`, `TcpExtTCPAbortOnData +1`. Это 1 повторная передача на 1609 исходящих сегментов в этой выборке, около 0,062% как отношение счётчиков (не packet loss). В другом коротком интервале сообщалось о +267 retrans и +19 SYN retrans. Именно непостоянство указывает на необходимость захватывать время отказа.

### 14.2. Нагрузка от самих инструментов

В позднем снимке `ps` ntopng имел RSS 213452 KiB, tcpdrop-bpfcc 209680 KiB, tcpaccept-bpfcc 181580 KiB, bpftrace 109448 KiB. В сумме около 697 MiB RSS, но общие страницы памяти могут пересекаться; это не точная дополнительная RAM. ntopng показывал %CPU 13.8 в том снимке. next-server занимал около 877228 KiB. Нужно учитывать наблюдателей при оценке ресурсов, ограничивать журнал, не запускать десятки BPF-инструментов одновременно. `vmstat 1 10` показал CPU idle в отдельных строках 78–94%, iowait 0–1%, steal 0%, swap in/out почти нулевые. На момент измерения не видно постоянной критической нагрузки.

### 14.3. SSH-сканирования и fail2ban — ещё одна проверенная гипотеза

В `journalctl -u ssh --since '30 minutes ago'` наблюдалось много посторонних попыток входа: invalid user, authenticating user, disconnect [preauth]. Выполнялось `sshd -T | grep -E 'passwordauthentication|permitrootlogin|maxstartups'`: `permitrootlogin without-password`, `passwordauthentication yes`, `maxstartups 10:30:100`, `persourcemaxstartups none`. `systemctl status fail2ban` вернул `Unit fail2ban.service could not be found.` Это зафиксированная поверхность атаки и отдельный вопрос безопасности, но не доказательство DDoS или причины разрывов авторизованных сессий. Нет подтверждения, что fail2ban был установлен или sshd был перенастроен. При будущей проверке оценить темп новых подключений, preauth-сессии и конкретное сообщение обрыва; не отключать доступ по SSH вслепую. Изменения auth обсуждать отдельно и сохранять резервный доступ.

## 15. Альтернативный проект, который был разработан, но не внедрён

До решения использовать CDN рассматривалась универсальная схема с дополнительным edge VPS у другого провайдера: HAProxy TCP 80/443 → WireGuard 10.77.0.0/24 → существующий Traefik. Был создан реальный архив `edge-gateway-kit.zip`. В отличие от CDN, он не привязан к одному домену; TLS оставался на origin, PROXY v2 передавал исходный IP. В архиве предусмотрены WireGuard UDP/51820, MTU 1380, origin 10.77.0.1, edge 10.77.0.2 и далее. В документации рассматривались DNS failover, несколько edge, trustedIPs и откат. Важно: это **не установленные на VPS диагностические скрипты**, а подготовленный комплект. Развёртывание не подтверждено; пользователь предпочёл не арендовать новый VPS.

| Файл в архиве                            | Назначение                                                                          |
| --------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `origin/01-init.sh`                               | Инициализация WireGuard origin, локальная генерация ключа |
| `origin/02-add-peer.sh`                           | Добавление peer с проверками и резервной копией          |
| `edge/01-key.sh`                                  | Генерация ключей edge                                                          |
| `edge/02-connect.sh`                              | Настройка WireGuard на edge                                                        |
| `edge/03-install-proxy.sh`                        | Установка HAProxy после готовности Traefik                            |
| `edge/haproxy.cfg`                                | Универсальный L4-прокси TCP 80/443                                         |
| `tools/check-edge.sh`                             | Проверка маршрута по IP с сохранением Host/SNI                  |
| `tools/diagnostics.sh`                            | Сбор диагностики edge/origin                                                   |
| `tools/common.sh`                                 | Общие функции скриптов                                                    |
| `traefik/static-merge.yml`, `compose-flags.txt` | Добавление только доверенных PROXY IP                               |
| `dns/README.md`, `edge/FIREWALL.md`             | План DNS/failover и firewall                                                             |
| `README.md`, `TESTS.md`                         | Инструкция и проверки комплекта                                   |

Перед будущим внедрением прочитать исходный README, не запускать на production без теста. Существующая сеть Docker не должна пересекаться с VPN. Отдельный edge не спасает от полной недоступности единственного origin; DNS failover не переносит открытые соединения. Варианты Smart Web Security, выделенного IP CDN, DNS ANAME также обсуждались; не были реализованы. Не фиксировать исторические цены как актуальные.

## 16. Разбор отдельных отказов при внедрении CDN

### 16.1. Импорт сертификата: ошибка нескольких сертификатов

Сначала в поле сертификата был передан fullchain, Certificate Manager ответил `certificate: найдено несколько сертификатов`. Исправили разделением leaf и chain. Выполненная последовательность (без отображения закрытого ключа):

```bash
umask 077
mkdir -p /root/swimtab-cert
ACME=/opt/traefik/acme.json
jq -er '[.[] | .Certificates[]? | select(.domain.main == "swimtab.ru")][0].certificate' "$ACME" | base64 -d > /root/swimtab-cert/fullchain.pem
jq -er '[.[] | .Certificates[]? | select(.domain.main == "swimtab.ru")][0].key' "$ACME" | base64 -d > /root/swimtab-cert/privkey.pem
cd /root/swimtab-cert
openssl x509 -in fullchain.pem -out cert.pem
awk '/-----BEGIN CERTIFICATE-----/ {n++} n >= 2 {print}' fullchain.pem > chain.pem
grep -c 'BEGIN CERTIFICATE' cert.pem
grep -c 'BEGIN CERTIFICATE' chain.pem
```

Получено 1 сертификат leaf, 2 сертификата chain; CN swimtab.ru; SAN только swimtab.ru; issuer Let's Encrypt YR1; срок 17.10.2026 06:40:36 — 15.01.2027 06:40:35 UTC. Временные файлы были удалены. Импортированную копию необходимо обновить отдельно; схема автоматизации не реализована. Не вставлять приватный ключ в чат и не выгружать full `acme.json`.

### 16.2. Origin: HTTPS есть, но соединение небезопасно

Причина доказана: DNS origin корректный, маршрутизация работает, но openssl с SNI origin возвращал `TRAEFIK DEFAULT CERT` (self-signed), curl error 60. Проверка `docker compose config` и `docker inspect file-share-http` показала, что правило `Host(swimtab.ru) || Host(origin.swimtab.ru)` было фактически применено. Обычный `docker compose up -d --no-deps http` без изменения конфига не помог (контейнер остался Running). После разделения HTTPS-роутеров Traefik выдал сертификат origin. Историческая правка:

```yaml
# В http.labels: старый основной HTTPS rule заменён
- "traefik.http.routers.file-share.rule=Host(`swimtab.ru`)"
- "traefik.http.routers.file-share-origin.rule=Host(`origin.swimtab.ru`)"
- "traefik.http.routers.file-share-origin.entrypoints=websecure"
- "traefik.http.routers.file-share-origin.service=file-share"
- "traefik.http.routers.file-share-origin.tls=true"
- "traefik.http.routers.file-share-origin.tls.certresolver=letsencrypt"
```

HTTP-роутер `file-share-http` на web сохраняет оба домена и HTTPS redirect. В 20:07 МСК после `docker compose config -q && docker compose up -d --no-deps http` HTTP-контейнер был пересоздан за 8,8 с; отдельный origin появился в ACME, curl HTTP/2 200. Основной сертификат сохранился. Не установлен конкретный механизм, почему общий роутер первоначально не инициировал нужный сертификат; исправление подтверждено практически.

### 16.3. CDN: сначала неправильный SSL, затем правильный

В 20:12 МСК один и тот же адрес `188.72.112.1` в первых попытках отдавал Yandex wildcard `*.yccdn.cloud.yandex.net`, не соответствующий swimtab.ru, затем CN swimtab.ru с валидной цепочкой. Это было до переключения публичного DNS. `curl --connect-to` сохранял Host/SNI swimtab.ru. Никакой повторной правки origin при этом не требовалось; наиболее вероятно, применялась конфигурация CDN. Не путать этот отказ с self-signed сертификатом origin (два разных TLS-участка).

### 16.4. Apex DNS: временное отсутствие A и отрицательный кеш

Spaceweb отверг создание CNAME на корне зоны. После удаления/замены A некоторые резолверы временно видели только SOA. В 20:14–20:18 МСК с VPS Cloudflare и ns1.spaceweb.ru давали A 188.72.112.1 TTL 600; Google и Яндекс — пустой A при выводе только Answer, origin продолжал возвращать 80.93.61.83. Все четыре резолвера (77.88.8.8, 8.8.8.8, 1.1.1.1, 9.9.9.9) давали для CDN hostname один IP, TTL 300. Обычный VPS curl в 20:17:56 получил HTTP/2 200 через CDN. Windows ещё возвращал SOA serial 2026101627; TTL 537 → 527 → 409 → 341 → 336 → 299; `Resolve-DnsName -No-Cache` не существует; `ipconfig /flushdns` требовал повышения. `nslookup` к ns1.spaceweb.ru (77.222.50.244) и 1.1.1.1 также не показал A. `curl` без resolve выдавал error 6, с `--resolve` в 20:20:22 — HTTP/1.1 200, Cache-Host yccdn-m9-12. Следовательно, Windows не получал A, хотя HTTPS по принудительному IP работал. Отрицательный кеш — вероятное объяснение; одинаковый TTL у разных DNS мог означать общий кеш или перехват DNS, но это не было доказано. DoH и hosts были предложены, их выполнение не подтверждено. Окончательное восстановление обычного DNS на этом ПК отдельно не зафиксировано.

При следующем переключении избегать промежутка без A: редактировать запись атомарно, заранее уменьшить TTL, проверить все авторитетные NS и SOA serial, не удалять MX/TXT/SRV. Проверить `dig +norecurse` с нескольких независимых сетей. Не переносить зону, если временное решение работает и пользователь отложил изменение. Фиксированный адрес CDN без выделенного IP — не гарантия постоянства. Два разных `Cache-Host` при одном IP — наблюдение, не доказательство конкретной схемы anycast.

## 17. Операционный сценарий повторного инцидента (в дополнение к разделу 4)

### 17.1. Первые пять минут: собрать, не лечить вслепую

1. Записать UTC, точный URL/файл, симптом и код браузера, сеть/оператора, открываются ли другие домены на том же VPS, SSH, HTTP против HTTPS. По возможности повторить с другого подключения.
2. Проверить normal, direct, CDN и origin. Выполнить именно GET проблемного файла, например PDF, а не только HEAD главной. Сохранить timings. Сравнить обычный DNS с авторитетным и DoH при error 6.
3. На VPS проверить жив ли `network-capture`, посмотреть `net-retrans-v2` и `net-drop`, сохранить PCAP до ротации. Одновременно записать short sample на клиенте в Wireshark. Ничего не перезапускать до фиксации доказательств, если это не требуется для аварийного восстановления.
4. Сопоставить точный поток, SYN/SYN-ACK/ACK, TLS и HTTP. Если запрос через CDN — клиентская сессия не видна на ens3, искать соединение CDN→origin и связать по времени, URL и x-request-id. CDN может отвечать из кеша, тогда origin-запроса вообще не будет.
5. Проверить ресурсы, Docker, logs и состояние CDN. Отдельно отметить normal DNS error 6, SSL error 60, HTTP 499/502/504 и stale content, не смешивать их.

### 17.2. Четыре сценария, при которых следует принимать разные решения

**DNS:** direct и CDN с принудительными адресами исправны, normal не резолвится. Проверять записи/NS/negative cache/interception, а не менять Traefik. **Сеть:** TCP/TLS на прямом пути не устанавливается или длительно передаётся; в тот же период CDN работает. Нужна трассировка и синхронный PCAP. **Приложение:** TCP и TLS исправны, сервер реально отвечает 502 или висит на TTFB. Проверять upstream, restart/OOM, запрос и Nginx. **Данные/кеш:** получен 200, но устарела страница. Сравнить содержимое ответа CDN, прямого origin и исходного файла на диске, Cache-Control/ETag/Last-Modified; не отключать всё кеширование без установленной причины.

### 17.3. Дополнительная проверка актуальности опубликованных результатов

```bash
# Подставить существующий относительный URL с ведущим /
P='/PATH/TO/ACTUAL/RESULT.html'
OUT=$(mktemp -d)
chmod 700 "$OUT"
for ROUTE in origin cdn; do
  if [ "$ROUTE" = origin ]; then
    curl --max-time 30 --resolve swimtab.ru:443:80.93.61.83 -sS -D "$OUT/$ROUTE.headers" -o "$OUT/$ROUTE.body" "https://swimtab.ru$P"
  else
    curl --max-time 30 -sS -D "$OUT/$ROUTE.headers" -o "$OUT/$ROUTE.body" "https://swimtab.ru$P"
  fi
done
sha256sum "$OUT"/*.body
for f in "$OUT"/*.headers; do echo "=== $f ==="; grep -Ei 'HTTP/|etag|last-modified|cache-control|age|cache-host|content-length' "$f"; done
```

Это новая инструкция, не исторический результат. Разные хеши требуют оценки динамических полей и статус-кодов; одинаковые хеши не гарантируют актуальность файла, если FTP публикация не прошла. Сопоставить с правильным файлом в `/root/file-share-traefik/data`, а не предполагать точный путь из URL без проверки Nginx.

## 18. Источники и границы восстановления

Первая часть досье — расширенный прежний отчёт. При подготовке редакции 2 повторно просмотрены терминальные файлы:

- `Вставленный текст (2)(3).txt`: строки 425–539 — status network-capture и извлечение SSH PCAP, 540–580 — зависание установщика и sshd/fail2ban, 617–880 — установка ntopng/PF_RING/Redis, 900–1157 — BCC, TCP/интерфейс/CPU/ошибка запуска. В этом файле есть посторонние IP и сырые логи; они не включены в публичные выдержки.
- `Вставленный текст(20261129-162642).txt`: строки 121–140 — скрипт nstat и результат; 143–299 — tcpdrop и stack traces; 312–490 — системные счётчики; 509–543 — точный bpftrace; 544–589 — vmstat, процессы и bind-адреса.
- `Вставленный текст(20261129-170424).txt` / `...170714.txt`: конфигурация Traefik, исходный сертификат, ошибка origin, исправление и HTTP 200.
- `Вставленный текст(20261129-171219).txt` / `...171326.txt`: TLS CDN до/после применения, заголовки, прямой маршрут.
- Текстовые сообщения с DNS/Windows после смены A — в текущей переписке; исходный edge-gateway-kit.zip и его README — проверены отдельно.

Ранние чаты 28–29 ноября восстановлены по доступным итогам и отдельным точным значениям, но не по всем оригинальным вложениям `...102229`, `...102328`, `...102437`, `...102740`, `...104945`. Поэтому не заявляем полноту буквально каждой команды ранней диагностики. В частности, не восстановлены исходная матрица доменов, все пакетные captures, точная команда первого краткого захвата, окончательный файл конфигурации ntopng, полный список всех пользовательских ошибок и исходный код автообновления страницы. Наличие новых скриптов в этом документе не означает, что они уже установлены на VPS. Живое состояние VPS после 29 ноября нужно подтвердить отдельно.

Главный итог: мы не просто переключили CDN — мы разделили разные классы отказов, записали SSH-поток, сравнили DNS/TCP/TLS/HTTP, поставили долгоживущий пакетный сбор и наблюдателей ядра, выявили отдельные проблемы SSL и DNS при миграции и сохранили альтернативный проект L4 edge. Причина первоначальной сетевой нестабильности всё ещё не доказана.
