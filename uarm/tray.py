"""Passive tray transitions and cycle ownership (hardware reader is injectable)."""
import fcntl
import os
import time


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

    def command(self, action):
        """One checked Linux optical command; caller holds supervisor lease."""
        if action not in ('close', 'open'):
            raise ValueError('invalid tray action')
        current = self()
        if action == 'close' and current != 2:
            raise ValueError('tray is not confirmed open')
        if action == 'open' and current != 4:
            raise ValueError('disc is not confirmed ready for eject')
        fd = os.open(self.device, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            fcntl.ioctl(fd, 0x5319 if action == 'close' else 0x5309, 0)
        finally:
            os.close(fd)
        return {'action': action, 'previous_status': current}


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
