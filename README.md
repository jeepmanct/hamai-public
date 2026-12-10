# hamai

A self-hosted amateur radio news and reference hub that runs on a Raspberry Pi. It collects ham radio news from hundreds of sources, summarizes and ranks it, shows band conditions and what is on the air, emails a daily digest and a Sunday roundup, and can share a view-only copy with friends or your club.

Python standard library plus a few packages, SQLite, and one web page. No cloud account is needed except for the optional AI features.

## Install

On Raspberry Pi OS, Debian or Ubuntu with Python 3.11 or newer:

```
curl -fsSL https://raw.githubusercontent.com/jeepmanct/hamai-public/main/get.sh -o get.sh && bash get.sh
```

or by hand:

```
git clone https://github.com/jeepmanct/hamai-public ~/hamai
cd ~/hamai && ./install.sh
```

The installer asks for your callsign, grid square, state, time zone, a Claude API key and a panel password (all optional), installs the few system packages it needs (using `sudo`), builds the database, runs the tests, adds the scheduled jobs to your crontab, starts the web panel and does a first collection. Running it again is safe: it keeps your settings.

When it finishes, open `http://<your-pi>:8765/` from a device on your network.

> **Security:** without a panel password, anyone on your network can read the panel. Do not forward port 8765 to the internet. For remote access use [Tailscale](https://tailscale.com/).

Installer options: `--callsign`, `--grid`, `--state`, `--timezone`, `--api-key`, `--password`, `--email`, `--semantic` (search by meaning, about 300 MB), `--no-apt`, `--no-cron`, `--no-start`, `--print-cron`, `-y` (ask nothing).

## What it does

### News
- Collects from national societies, DX and contest groups, clubs, forums, mailing lists, blogs, podcasts, YouTube channels, ham software releases, Hacker News and GitHub. Edit the list in `sources.json`.
- Summarizes each story and scores it 1 to 5 for a licensed operator.
- Merges duplicate coverage of the same event.
- Today, News, Top and This week views, full-text search, followed topics, saved stories and notes, read tracking, RSS feed.
- Weekly "what happened" briefing on the busiest topics.
- Looks for new sources and suggests fixes for feeds that break.

### On the air
- HF and VHF band conditions and space weather (N0NBH, NOAA).
- Ionosonde readings with what they mean for NVIS and DX.
- Contests, DXpeditions with beam heading and distance from your station, and a rough open-band estimate.
- Local tab: National Weather Service alerts, your nets and meetings, local posts, and for Connecticut the CT ARES level.
- New and upgraded licensees in your ZIP codes, from FCC daily files.

### Reference and learning
- Explain any story, glossary, daily lesson, topic overviews and timelines.
- A starting path for new hams, an organizations directory and a gear and software tracker.
- Callsign lookup (needs your QRZ XML subscription).
- Search your own copy of the ARRL Handbook. You supply the files; none are included.
- Ask a question and get an answer drawn from the collected stories.

### Email and alerts
- A daily digest and a Sunday roundup, sent through your own mail account.
- Subscribers confirm by email and can unsubscribe from any message.
- Phone alerts through [ntfy](https://ntfy.sh/) for top stories, watched DX and problems.

### Sharing
- View-only links for friends or a club, one per person or group. You choose the tabs and an expiry date, and can revoke a link at any time.
- Visitors cannot see your saved stories or ratings. Everyone using the same link shares that link's thumbs and saved list.

### Looks after itself
- Nightly backup, status checks, cost guard and a self-test.
- Rate stories and the ranking learns your taste.
- An optional nightly maintainer drafts fixes for recurring failures. It waits for your approval unless you turn on auto-apply.

## Cost

Without a Claude API key it runs on keyword tagging, with no AI summaries or Ask. With a key, expect a few dollars for the first backlog and a few dollars a month after that. `monthly_budget_usd` in `config.toml` (default 10) caps the spend.

## Settings

All settings live in `config.toml`, created by the installer from `config.example.toml`, which explains each one.

- **Time zone:** `timezone`, such as `America/Chicago`. It sets email send times, net schedules and quiet hours. Without it, the Pi's own zone is used. The scheduled jobs in your crontab run on the Pi's clock, so keep the two the same unless you have a reason not to.
- **Your area:** `owner_name`, `qth_lat`, `qth_lon`, `home_state`, `nws_zone`, `licensee_zips`.
- **Local nets and repeaters:** edit `local_nets.json` and `local_repeaters.json` (formats below).
- **Local feeds:** add `"local": true` to a feed in `sources.json`.

`local_nets.json`, with times in your time zone:

```json
{"events": [{"name": "Club net", "start": "20260106T200000", "rrule": "FREQ=WEEKLY;BYDAY=TU", "mins": 30,
             "where": "146.520 MHz", "desc": "Open to all"}]}
```

`local_repeaters.json`:

```json
{"repeaters": [{"call": "N0CALL", "town": "Anytown", "note": "146.940, PL 100.0"}]}
```

## Email setup

1. Create `mail.conf` with `smtp_host`, `smtp_port`, `username` and `sender`.
2. Put the mail account's app password in `mail-password.txt`.
3. Set `recipients` in `config.toml`.
4. Run `./install.sh` again to add the email jobs.

## Remote access and sharing

For your own phone, install Tailscale on the Pi and run:

```
sudo tailscale serve --bg --https=10000 http://127.0.0.1:8765
```

Set `public_url` to that address.

Share links are served by a separate server on `127.0.0.1:8766`. To make them reachable by people outside your network, publish **only that port**:

```
sudo tailscale funnel --bg --https=8443 --set-path=/hub http://127.0.0.1:8766
```

Then set `share_url = "https://<host>.<tailnet>.ts.net:8443/hub"` and create links on the Sharing tab. Never put port 8765 on a public address.

## Updating

```
cd ~/hamai && git pull && ./install.sh
```

If you have edited `sources.json` or the local JSON files, run `git stash` before pulling and `git stash pop` after.

## Limits

- Nearby contests, hamfests and the new-licensee list assume a US station.
- The CT ARES status panel works only for Connecticut.

## License

MIT. See [LICENSE](LICENSE) and [THIRD_PARTY.md](THIRD_PARTY.md).
