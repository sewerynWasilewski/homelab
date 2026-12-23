# Headscale: dodanie nowej osoby do VPN

Serwer: `https://headscale.swasilewski.pl`. Komendy admina uruchamiasz na proxy VM
(`ssh -J root@46.62.184.91 root@10.10.10.2`).

> Bez polityki ACL każdy w tailnecie widzi wszystko: całą sieć `10.10.10.0/24`,
> exit node i urządzenia innych osób. Przed dodaniem kogoś spoza siebie
> warto ustawić `policy.path` w `config/config.yaml`.

## 1. Admin: utwórz użytkownika

```
docker exec headscale headscale users create <imie>
docker exec headscale headscale users list        # zapamiętaj ID
```

## 2. Osoba: zainstaluj Tailscale i wskaż serwer

| System | Jak |
|---|---|
| macOS | Tailscale → Settings → Accounts → przytrzymaj **⌥ Option** i kliknij **Add account…** → `https://headscale.swasilewski.pl` |
| iOS / Android | Settings → Accounts → menu **⋯** → **Use an alternate server** → `https://headscale.swasilewski.pl` |
| Windows | `tailscale login --login-server https://headscale.swasilewski.pl` |
| Linux | `sudo tailscale up --login-server https://headscale.swasilewski.pl --accept-routes` |

Po zalogowaniu otworzy się strona Headscale z komendą w stylu:

```
headscale auth register --auth-id hskey-authreq-XXXX --user USERNAME
```

Osoba wysyła ją adminowi. Ten identyfikator nie jest sekretem, służy tylko do
zatwierdzenia tego jednego urządzenia.

## 3. Admin: zatwierdź urządzenie

```
docker exec headscale headscale auth register --auth-id hskey-authreq-XXXX --user <imie>
docker exec headscale headscale nodes list
```

Alternatywa bez kroku 2 (np. dla serwera albo gdy admin konfiguruje sprzęt sam):
jednorazowy klucz z krótkim terminem.

```
docker exec headscale headscale preauthkeys create --user <ID> --expiration 1h
tailscale up --login-server https://headscale.swasilewski.pl --auth-key <klucz>
```

## 4. Osoba: korzystanie

- Sieć homelaba (`10.10.10.x`) działa od razu, jeśli klient ma włączone
  **Use Tailscale subnets** (Linux: `--accept-routes`).
- Exit node (cały ruch przez Hetznera): menu Tailscale → **Exit Node** →
  `proxy-router`. Najlepiej z włączonym **Allow LAN access**.

## Odebranie dostępu

```
docker exec headscale headscale nodes list
docker exec headscale headscale nodes delete --identifier <ID>   # jedno urządzenie
docker exec headscale headscale users destroy --identifier <ID>  # cała osoba (najpierw usuń jej urządzenia)
```
