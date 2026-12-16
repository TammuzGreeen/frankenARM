"""Recognition Helper's camera.frame quality logic (MIT), adapted to native MJPEG.

Only decoded, reduced-resolution analysis is transformed. The selected camera
JPEG is always retained independently, byte-for-byte. Scores at this resolution
are not interchangeable with Helper's full-resolution ROI thresholds.
"""
import cv2
import numpy as np

WIDTH, HEIGHT = 640, 360
MOTION_WIDTH, MOTION_HEIGHT = 160, 100
SEVERE_BLUR_FLOOR = 20.0


def analyze(jpeg, *, rotation=180, roi=(.15, .1, .85, .9)):
    frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None or frame.shape[:2] != (2160, 3840):
        raise ValueError('native 3840x2160 JPEG required')
    if rotation == 180:
        frame = cv2.rotate(frame, cv2.ROTATE_180)
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = roi
    crop = frame[int(y1*h):int(y2*h), int(x1*w):int(x2*w)]
    if not crop.size:
        raise ValueError('empty camera ROI')
    gray = cv2.cvtColor(cv2.resize(crop, (WIDTH, HEIGHT)), cv2.COLOR_BGR2GRAY)
    return gray


# Fine-detail sharpness is measured at native resolution on the central disc
# label/rim region. The 640x360 whole-ROI Laplacian cannot see small print.
FINE_REGION = (.2, .2, .8, .8)
FINE_SOFT_RATIO = .6


def fine_sharpness(jpeg, *, rotation=180, roi=(.15, .1, .85, .9)):
    """Variance of the Laplacian over the central region of the native-resolution ROI."""
    frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if frame is None or frame.shape[:2] != (2160, 3840):
        raise ValueError('native 3840x2160 JPEG required')
    if rotation == 180:
        frame = cv2.rotate(frame, cv2.ROTATE_180)
    h, w = frame.shape
    x1, y1, x2, y2 = roi
    crop = frame[int(y1*h):int(y2*h), int(x1*w):int(x2*w)]
    if not crop.size:
        raise ValueError('empty camera ROI')
    ch, cw = crop.shape
    fx1, fy1, fx2, fy2 = FINE_REGION
    centre = crop[int(fy1*ch):int(fy2*ch), int(fx1*cw):int(fx2*cw)]
    return round(float(cv2.Laplacian(centre, cv2.CV_64F).var()), 2)


def metrics(gray, previous=None):
    """Helper: mean brightness, stddev, white fraction, 160x100 motion, Laplacian."""
    gray = (np.frombuffer(gray, dtype=np.uint8) if isinstance(gray, bytes)
            else np.asarray(gray, dtype=np.uint8)).reshape((HEIGHT, WIDTH))
    small = cv2.resize(gray, (MOTION_WIDTH, MOTION_HEIGHT)).astype(np.float32)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    motion = float(np.mean(np.abs(small - previous))) if previous is not None else None
    mean, contrast = float(gray.mean()), float(gray.std())
    white = float(np.mean(gray > 250))
    return {'brightness': round(mean, 2), 'contrast_stddev': round(contrast, 2),
            'white_fraction': round(white, 4), 'sharpness': round(sharpness, 2),
            'motion': round(motion, 2) if motion is not None else None,
            'stable': motion is not None and motion < 3,
            'usable': 5 < mean < 250 and white < .55 and
                      (contrast > 8 or (contrast > 3 and sharpness >= SEVERE_BLUR_FLOOR)),
            'small': small}


def changed(gray, empty):
    """Helper's changed-pixel fraction against the calibrated empty view."""
    small = cv2.resize((np.frombuffer(gray, dtype=np.uint8) if isinstance(gray, bytes)
                        else np.asarray(gray, dtype=np.uint8)).reshape((HEIGHT, WIDTH)),
                       (MOTION_WIDTH, MOTION_HEIGHT)).astype(np.float32)
    return float(np.mean(np.abs(small - empty) > 25))


class Selection:
    """Bounded, scene-relative manual selection. No empty-tray action required."""
    def __init__(self, *, warmup=2.0, severe_floor=SEVERE_BLUR_FLOOR):
        self.warmup, self.severe_floor = warmup, severe_floor
        self.first_at = None
        self.previous = None
        self.frames_examined = 0
        self.stable_count = 0
        self.best = None
        self.last = None
        self.peak = 0.
        self.peak_fine = 0.
        self.soft_frames = 0
        self.qualifying_frames = 0
        self.reason = ''

    def observe(self, gray, original, now, fine=None):
        if self.first_at is None:
            self.first_at = now
        self.frames_examined += 1
        row = metrics(gray, self.previous)
        self.previous = row.pop('small')
        if fine is not None:
            row['label_sharpness'] = fine
        self.last = row
        if now - self.first_at < self.warmup:
            self.stable_count = 0
            return False
        if row['usable'] and row['stable']:
            self.peak = max(self.peak, row['sharpness'])
            if fine is not None:
                self.peak_fine = max(self.peak_fine, fine)
        # Sparse labels can be legible at low whole-image edge density.
        # A strict blur floor and within-scene peak comparison replace the
        # old texture-dependent fixed 550 threshold; optical readability is
        # still subject to operator review before dataset save.
        required = max(self.severe_floor, self.peak * .55)
        qualified = row['usable'] and row['stable'] and row['sharpness'] >= required
        # Soft frame (autofocus still hunting): fine detail far below the scene's best.
        if fine is not None and qualified and fine < self.peak_fine * FINE_SOFT_RATIO:
            qualified = False
            self.soft_frames += 1
        self.stable_count = self.stable_count + 1 if qualified else 0
        if self.stable_count >= 12:
            self.qualifying_frames += 1
            if self.best is None or (row.get('label_sharpness') or row['sharpness']) > (
                    self.best['metrics'].get('label_sharpness') or self.best['metrics']['sharpness']):
                self.best = {'original': original, 'metrics': row, 'frame_index': self.frames_examined}
        return self.stable_count >= 16 and self.best is not None

    def report(self):
        passed = self.best is not None and self.stable_count >= 16
        if passed:
            reason = 'sharpest stable, scene-relative qualifying frame after warm-up'
        elif not self.frames_examined:
            reason = 'camera disconnected or no fresh frames'
        elif self.last and not self.last['usable']:
            reason = 'unusable brightness, contrast or overexposure; check lighting'
        elif self.peak < self.severe_floor:
            reason = f'severe blur: peak Laplacian {self.peak:.1f} < {self.severe_floor:.1f}'
        else:
            reason = f'no 16-frame stable streak; peak {self.peak:.1f}, stable count {self.stable_count}'
        return {'status': 'qualified' if passed else 'rejected',
                'reason': reason,
                'frames_examined': self.frames_examined, 'stable_count': self.stable_count,
                'qualifying_frames': self.qualifying_frames,
                'peak_sharpness': round(self.peak, 2),
                'peak_label_sharpness': round(self.peak_fine, 2),
                'soft_frames_rejected': self.soft_frames,
                'sharpness_floor': round(max(self.severe_floor, self.peak * .55), 2),
                'last_metrics': self.last,
                'selected_frame': self.best['frame_index'] if self.best else None,
                'selected_metrics': self.best['metrics'] if self.best else None,
                'analysis_resolution': f'{WIDTH}x{HEIGHT}', 'motion_resolution': '160x100'}
