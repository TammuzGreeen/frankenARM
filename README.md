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

`released-simulated/` contains synthetic bytes and is never a real media library. Real release requires separate verified process/probe evidence; no real extractor is connected to the Web UI yet. Direct MakeMKV and CDDA/FLAC **adapters** are present, but device access is disabled and MakeMKV is not in the image. See `docs/deployment.md`.
