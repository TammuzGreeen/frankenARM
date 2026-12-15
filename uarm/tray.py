"""Passive tray transitions and cycle ownership (hardware reader is injectable)."""
import fcntl
import os
import time


class TrayTransitionError(ValueError):
    """An accepted ioctl did not produce an observed physical transition."""
    def __init__(self, action, previous, observed):
        self.action, self.previous_status, self.observed_status = action, previous, observed
        super().__init__(f'{action} ioctl returned but tray did not reach expected status; '
                         f'previous={previous}, last={observed}; check drive lock and use guarded manual recovery')


class LinuxTrayReader:
    """Read-only CDROM_DRIVE_STATUS. Never closes/ejects a drive."""
    def __init__(self, device):
        self.device = device

    def __call__(self):
        fd = os.open(self.device, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            return fcntl.ioctl(fd, 0x5326, 0xFFFF)
        finally:
            os.close(fd)

    def disc_type(self):
        """Linux CDROM_DISC_STATUS: a successful CDDB TOC does not mean CDDA."""
        fd = os.open(self.device, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            return fcntl.ioctl(fd, 0x5327, 0xFFFF)
        finally:
            os.close(fd)

    def command(self, action, *, timeout=4, interval=.25, spin_up=45, unconditional=False):
        """One checked ioctl, then confirm movement after closing command fd.

        `unconditional` skips the disc-ready precondition for 'open' only: it is the
        operator pressing the eject button, whatever the drive is doing.
        """
        if action not in ('close', 'open'):
            raise ValueError('invalid tray action')
        if timeout <= 0 or interval <= 0:
            raise ValueError('invalid tray verification interval')
        current = self()
        if action == 'close' and current != 2:
            raise ValueError('tray is not confirmed open')
        if action == 'open' and current != 4 and not unconditional:
            raise ValueError('disc is not confirmed ready for eject')
        fd = os.open(self.device, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            fcntl.ioctl(fd, 0x5319 if action == 'close' else 0x5309, 0)
        finally:
            os.close(fd)
        started = time.monotonic()
        deadline = started + timeout
        observed = None
        while True:
            try:
                observed = self()
            except OSError:
                observed = None  # Unknown is never confirmation.
            if (observed == 2 if action == 'open' else observed in (1, 4)):
                return {'action': action, 'previous_status': current,
                        'observed_status': observed, 'physically_confirmed': True,
                        'method': 'CDROMEJECT' if action == 'open' else 'CDROMCLOSETRAY'}
            if action == 'close' and observed == 3:
                # CDS_DRIVE_NOT_READY: the tray is in and the disc is spinning up.
                deadline = max(deadline, started + spin_up)
            if time.monotonic() >= deadline:
                raise TrayTransitionError(action, current, observed)
            time.sleep(min(interval, max(.001, deadline - time.monotonic())))


class TrayCycle:
    """Track confirmed physical transitions; never mistake a post-rip eject for a new cycle."""
    def __init__(self, reader, *, samples=3, min_interval=.5):
        self.reader, self.samples, self.min_interval = reader, samples, min_interval
        self.last_poll = 0
        self.candidate = None
        self.count = 0
        self.known = None
        self.mode = 'idle'
        self.cycle = None

    def poll(self, now=None):
        now = time.monotonic() if now is None else now
        if now - self.last_poll < self.min_interval:
            return {'state': self.known or 'unknown', 'event': None}
        self.last_poll = now
        try:
            status = self.reader()
            state = 'open' if status == 2 else 'closed' if status in (1, 4) else 'unknown'
        except OSError:
            state = 'unknown'
        if state == 'unknown':
            self.count = 0
            return {'state': state, 'event': None}
        self.count = self.count + 1 if self.candidate == state else 1
        self.candidate = state
        event = None
        if self.count >= self.samples and self.known != state:
            previous, self.known = self.known, state
            if previous == 'closed' and state == 'open' and self.mode == 'idle':
                self.mode = 'calibrating'
                event = 'manual_empty_open'
            elif previous == 'closed' and state == 'open' and self.mode == 'ejected':
                event = 'post_rip_open'
            elif previous == 'open' and state == 'closed' and self.mode == 'ejected':
                self.mode, self.cycle = 'idle', None
                event = 'completed_disc_removed'
        return {'state': self.known or 'unknown', 'event': event, 'mode': self.mode}

    def captured(self, cycle):
        if self.mode != 'calibrating' or self.cycle is not None:
            raise RuntimeError('not awaiting a captured disc')
        self.cycle = cycle
        self.mode = 'captured'

    def ripping(self, cycle):
        if self.mode != 'captured' or self.cycle != cycle:
            raise RuntimeError('cycle mismatch')
        self.mode = 'ripping'

    def mark_ejected(self, cycle):
        if self.mode != 'ripping' or self.cycle != cycle:
            raise RuntimeError('unsafe post-rip eject')
        self.mode = 'ejected'
