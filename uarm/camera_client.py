"""Bounded transport for qualified stills from the host-owned camera stream."""
import json
import socket


def capture_host_frame(path):
    def exact(conn, count):
        data = bytearray()
        while len(data) < count:
            piece = conn.recv(min(65536, count-len(data)))
            if not piece:
                raise ValueError('host camera capture unavailable')
            data.extend(piece)
        return bytes(data)
    if path.is_symlink() or not path.is_socket():
        raise ValueError('host camera capture unavailable')
    with socket.socket(socket.AF_UNIX) as camera:
        camera.settimeout(65)
        camera.connect(str(path))
        camera.sendall(b'CAPTURE\n')
        header = exact(camera, 6)
        if header == b'FAIL!\n':
            size = int.from_bytes(exact(camera, 4), 'big')
            if not 1 <= size <= 4096:
                raise ValueError('camera quality rejection unavailable')
            reason = json.loads(exact(camera, size)).get('reason', 'not qualified')
            raise ValueError('camera rejected snapshot: ' + str(reason)[:150])
        if header != b'FRAME\n':
            raise ValueError('host camera capture unavailable')
        size = int.from_bytes(exact(camera, 4), 'big')
        if not 1 <= size <= 8192:
            raise ValueError('invalid camera metadata size')
        metadata = json.loads(exact(camera, size))
        images = []
        for maximum in (20, 20, 8):
            size = int.from_bytes(exact(camera, 4), 'big')
            if not 500 <= size <= maximum * 1024 * 1024:
                raise ValueError('invalid camera image size')
            image = exact(camera, size)
            if not image.startswith(b'\xff\xd8') or not image.endswith(b'\xff\xd9'):
                raise ValueError('invalid camera JPEG')
            images.append(image)
        if (metadata.get('qualification', {}).get('status') != 'qualified' or
                metadata.get('negotiated', {}).get('pixel_format') != 'MJPG' or
                (metadata['negotiated'].get('width'),metadata['negotiated'].get('height')) != (3840,2160)):
            raise ValueError('unqualified native camera capture')
        return (*images[:1], metadata, *images[1:])
