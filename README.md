# UARM — Universal Autonomous Ripping Machine

Independent **early development** prototype. The running UI is software-only: it neither opens the camera/drive nor runs MakeMKV/abcde on hardware. No production services or files are mounted. A simulated cycle demonstrates source selection, concurrent recognition/extraction, durable detention, and safe release.

```sh
cd /home/linus/projects/UARM
python3 -m unittest discover -s tests -v
python3 -m uarm.demo --state ./state
```

To run the LAN-bound UI on this host (Docker bridge is missing; Compose uses host networking and binds only the host's `192.168.9.119` address):

```sh
sudo docker compose up -d --build web
# http://192.168.9.119:18736
```

The LAN login username is `uarm`; the generated password is stored only in `state/.web-password` (mode `0600`). Read it locally with `cat state/.web-password` and do not paste it into chat or Git. HTTP Basic authentication is **not encrypted**; use only on a trusted LAN. See `docs/deployment.md` for network/security limits. State is ignored by Git. The prototype is **not** ready to manage a physical drive. No device is mounted into this UI container.

`released-simulated/` contains synthetic bytes and is never a real media library. Real release requires recorded probe/scan evidence and a deliberate source-bound filename preview. The Web UI can start a real worker only when explicitly armed in a qualified runtime; **the default Compose service has no devices**. Direct MakeMKV and CDDA/FLAC adapters are present, but MakeMKV is not in the Web image. See `docs/deployment.md`.

An opt-in foreground hardware supervisor and gated Web photo/rip controls are
under development (`uarm/hardware.py`, `uarm/real.py`). **Do not enable hardware
yet**: host CD/probe tools and a separate compatible test image are installed,
but image device access has not been qualified, and photo-to-disc custody,
tray integration and restart-time helper custody are incomplete; real audio release
also lacks tagging. No physical disc test has occurred. See
`docs/dependencies.md` and `docs/hardware-test.md` for prerequisites and
conditional commands; the default
Compose service is still device-free.
