# Physical-disc V3 webcam dataset (photo-only)

**Rip benchmark mode no longer exists.** References to it below are historical.

The **Physical-disc dataset capture** tab is separate from persistent rip benchmark
mode, physical ripping, masterlist uploads and the production review form. It uses
the existing host-owned camera service; the Web container has no camera device.
Neither a scan nor inference nor a media file is created by this feature.

1. Leave rip benchmark mode off and select the dataset tab: this temporarily
   suspends the running production supervisor. Use the webcam
   preview at the top of the page to position **one physical disc**, not its cover
   or booklet. Select **Physical-disc dataset capture → New / next disc**.
 2. Select **Capture full-frame snapshot**. The host-owned FFmpeg stream stays
     open and supplies fresh native 3840×2160 MJPEG frames to preview and
     snapshots. OpenCV analyzes a reduced ROI after two seconds of settling;
     it requires a stable 16-frame streak and chooses the sharpest qualifying
     frame from frames 12–16. Severely blurred, unstable or badly exposed bursts
     are rejected with a reason. Inspect the upright full-resolution link
    (browser zoom); **Delete / retake this snapshot** if unsuitable.
   You may retain up to eight distinct views of the same physical disc.
 3. Choose TV, movie, music or audiobook. Only category-relevant identification
    fields appear. Franchise is not requested; edition and printed identifier
    are optional advanced fields. Leave unknown values blank. Entered values
    default to **Visible on retained snapshot** only if the printed fact is
    actually in the disc photograph; otherwise open that field's optional
    Evidence control, select **Independently confirmed**, and provide a source.
    With multiple photographs, choose which retained image supports a visible
    fact. A cover or booklet is not disc evidence. Media category is recorded
    separately and is not automatically presented as photograph-verified V3
    `media_type`. Supplemental music, audiobook, movie year and track-count
    fields retain their own provenance. Select a disc format only when known.
4. Select **Save disc and ground truth**, then **New / next disc**. All retained
   views share a single physical-disc ID and the same validated truth. Drafts
   survive page reload in the same browser; only saved discs enter the manifest.

 Saved originals and the V3 schema-version-1 manifest live at
`state/benchmark-v3-webcam/images/` and
`state/benchmark-v3-webcam/manifest.json`, entirely separate from
`state/benchmark/snapshots/` and older imported cover/masterlist photos. An
 MJPEG camera uses FFmpeg stream copy to retain the camera's original full-frame
 JPEG bitstream. A separately re-encoded 180°-rotated full-resolution inspection
  JPEG, plus a distinct disc-region model crop, live in
  `state/benchmark-v3-webcam/derived/`, **not** in `images/`.
  Both derivatives have their own hashes and transform provenance. Native MJPEG
  is required for qualified snapshots; YUYV capture does not qualify.
  Captures record confirmed negotiated settings, control readouts,
 frame counts, brightness, contrast, motion, sharpness, duration and hashes.
  The V3 loader verifies each image hash and groups images by physical-disc ID.

The V3 runner's `--no-v1-regression` option allows a future independent
webcam-only run with an explicit `--import-dir` pointing to this directory
and a **separate** explicit `--output`. Its default behavior still includes
 V1 regression. This is a separate **model-comparison experiment**, not the
 Web checkbox's optical-disc benchmark mode. Do not launch model comparisons
 as part of routine production or diagnostic photography. The original
 camera-only authorization restriction is superseded by the standing production
 authorization in `docs/requirements.md`.

The camera-only host installs `requirements-camera.txt` into the ignored
`state/.camera-deps/` (for example, `python3 -m pip install --target
state/.camera-deps -r requirements-camera.txt`). The user unit at
`deploy/uarm-camera-preview.service` holds one native FFmpeg stream. The
 Web container has **no** camera device; its preview and manual captures use
 the private Unix socket. The host supervisor samples this shared camera for
 production and optional benchmark cycles.
The supervisor continues to control its own separate tray/drive policy; this
 service never operates the tray. A camera disconnect clears the latest frame
 and triggers a bounded retry. Fresh empty-tray calibration and qualified
 disc detection must precede automatic closure; sharpness alone is not proof
 that a disc is present.

The host preview service loads the optional calibrated setting file at
`state/benchmark-v3-webcam/camera-calibration/optimal.json` on startup. It
verifies ownership and readback before serving. The pre-change rollback record
is `baseline-20261109.json` in the same directory. To roll back focus, stop
the host preview service when idle, move `optimal.json` aside, set
`focus_automatic_continuous=1` using `v4l2-ctl` on the **dedicated** camera,
then start the service again. Never do this while capture is active. Manual
exposure produced nearly black frames during calibration and remains automatic.
