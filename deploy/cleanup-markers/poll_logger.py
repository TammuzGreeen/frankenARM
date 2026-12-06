"""Neutral per-poll status line; independent of any particular source file."""
import os


def install_poll_logger(namespace):
    original_scan = namespace["scan_once"]
    original_copy = namespace["copy_verified"]
    sequence = 0

    def logged(source_root, dest_root, db_path, min_age_seconds=120, dry_run=False, now=None):
        nonlocal sequence
        sequence += 1
        copies = []

        def counting_copy(source_path, dest_path, *args, **kwargs):
            result = original_copy(source_path, dest_path, *args, **kwargs)
            copies.append(source_path)      # only after a successful verified copy
            return result

        namespace["copy_verified"] = counting_copy
        namespace["markers_written_last"] = 0
        try:
            completed = original_scan(source_root, dest_root, db_path,
                                      min_age_seconds, dry_run, now)
        finally:
            namespace["copy_verified"] = original_copy
        print(f"POLL sequence={sequence} copied={len(copies)} "
              f"markers_written={namespace.get('markers_written_last', 0)} "
              f"dry_run={int(bool(dry_run))}", flush=True)
        return completed

    namespace["scan_once"] = logged
