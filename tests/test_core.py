"""Offline tests for protocol, registry, engine and queue (run with
``python -m unittest discover -s tests`` from the project root)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sony_wireless_importer import camera_registry, settings, sony_protocol
from sony_wireless_importer import transfer_engine as te
from sony_wireless_importer import transfer_queue as tq
from sony_wireless_importer.sony_protocol import BrowseFailed, SonyCameraClient

from fake_camera import FakeCamera


def build_camera(model: str = "ILCE-6400") -> FakeCamera:
    camera = FakeCamera(model)
    date_id = camera.add_date_tree("2025-12-16")
    camera.add_arw_preview_item(date_id, "DSC07430.ARW", "2025-12-16T02:45:34")
    camera.add_arw_preview_item(date_id, "DSC07431.ARW", "2025-12-16T02:46:00")
    camera.add_jpeg_item(date_id, "DSC07432.JPG", "2025-12-16T02:47:00")
    camera.add_raw_item(date_id, "DSC07433.ARW", "2025-12-16T02:48:00")
    return camera.start()


class ProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.camera = build_camera()
        cls.client = SonyCameraClient(cls.camera.host, cls.camera.port, timeout=5)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.camera.stop()

    def test_uses_repo_engine_as_base_class(self):
        names = [c.__name__ for c in SonyCameraClient.__mro__]
        self.assertIn("ImagingEdge", names, "SonyCameraClient must subclass the repo engine")

    def test_device_info_from_dd_xml(self):
        device = self.client.get_device_info()
        self.assertEqual(device.friendly_name, "ILCE-6400")
        self.assertIn("Sony", device.manufacturer)
        self.assertIn("ContentDirectory", " ".join(device.service_names()))

    def test_browse_tree(self):
        tree = self.client.browse_tree("PhotoRoot")
        titles = [c.title for c in tree.containers]
        self.assertIn("Date", titles)
        self.assertIn("2025-12-16", titles)
        self.assertEqual(len(tree.items), 4)
        item = next(i for i in tree.items if i.title == "DSC07430.ARW")
        self.assertEqual(item.date, "2025-12-16T02:45:34")
        self.assertEqual(item.container_title, "2025-12-16")
        self.assertEqual(len(item.res), 3)
        self.assertTrue(all(r.mime == "image/jpeg" for r in item.res))
        self.assertEqual({r.dlna_profile for r in item.res}, {"JPEG_SM", "JPEG_LRG", "JPEG_TN"})
        self.assertIsNone(item.res[0].size)  # the a6400 omits size attributes

    def test_pushroot_fault_raises_browse_failed(self):
        with self.assertRaises(BrowseFailed) as ctx:
            self.client.browse_page("PushRoot")
        self.assertEqual(ctx.exception.code, "701")

    def test_pushlist_endpoint_detected(self):
        self.assertTrue(self.client.pushlist_endpoint_available())


class ClassificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.camera = build_camera()
        cls.client = SonyCameraClient(cls.camera.host, cls.camera.port, timeout=5)
        cls.result = te.build_assets(cls.client)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.camera.stop()

    def test_enumeration_counts(self):
        counts = self.result.counts()
        self.assertEqual(counts["total"], 4)
        self.assertEqual(counts["preview"], 2)
        self.assertEqual(counts["jpeg"], 1)
        self.assertEqual(counts["raw"], 1)
        self.assertTrue(self.result.pull_ok)
        self.assertFalse(self.result.push_ok)
        self.assertTrue(self.camera.transfer_started)
        self.assertTrue(self.camera.transfer_ended)

    def test_arw_with_only_jpeg_is_preview_not_raw(self):
        asset = next(a for a in self.result.assets if a.remote_title == "DSC07430.ARW")
        self.assertTrue(asset.is_preview_of_raw)
        self.assertFalse(asset.raw_available)
        self.assertEqual(asset.content_kind, te.KIND_JPEG)
        self.assertEqual(asset.dlna_profile, "JPEG_LRG")  # LRG chosen among the three
        self.assertEqual(asset.mime, "image/jpeg")

    def test_real_raw_resource_is_preferred(self):
        asset = next(a for a in self.result.assets if a.remote_title == "DSC07433.ARW")
        self.assertTrue(asset.raw_available)
        self.assertFalse(asset.is_preview_of_raw)
        self.assertEqual(asset.content_kind, te.KIND_RAW)
        self.assertEqual(asset.size_hint, 8192)

    def test_plain_jpeg_item(self):
        asset = next(a for a in self.result.assets if a.remote_title == "DSC07432.JPG")
        self.assertEqual(asset.content_kind, te.KIND_JPEG)
        self.assertFalse(asset.is_preview_of_raw)

    def test_output_filenames_never_mislabel(self):
        by_title = {a.remote_title: a for a in self.result.assets}
        self.assertEqual(te.output_filename(by_title["DSC07430.ARW"]),
                         "DSC07430.preview.JPG")
        self.assertEqual(te.output_filename(by_title["DSC07432.JPG"]), "DSC07432.JPG")
        self.assertEqual(te.output_filename(by_title["DSC07433.ARW"]), "DSC07433.ARW")
        stamped = te.output_filename(by_title["DSC07432.JPG"], preserve_names=False)
        self.assertEqual(stamped, "20251216-024700 DSC07432.JPG")

    def test_import_mode_filters(self):
        assets = self.result.assets
        self.assertEqual([a.remote_title for a in te.filter_assets(assets, "raw_only")],
                         ["DSC07433.ARW"])
        self.assertEqual(len(te.filter_assets(assets, "jpeg_only")), 3)
        self.assertEqual(len(te.filter_assets(assets, "raw_jpeg")), 4)
        self.assertEqual(len(te.filter_assets(assets, "all")), 4)

    def test_raw_only_notice_when_no_raw_available(self):
        previews_only = [a for a in self.result.assets if a.is_preview_of_raw]
        count, notices = te.describe_selection(previews_only, "raw_only")
        self.assertEqual(count, 0)
        self.assertTrue(any("JPEG previews" in n for n in notices))

    def test_date_subfolder(self):
        asset = self.result.assets[0]
        self.assertEqual(te.date_subfolder(asset), "2025-12-16")


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.camera = build_camera()
        self.client = SonyCameraClient(self.camera.host, self.camera.port, timeout=5)
        self.result = te.build_assets(self.client)
        self.by_title = {a.remote_title: a for a in self.result.assets}
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name)

    def tearDown(self):
        self.client.close()
        self.camera.stop()
        self.tmp.cleanup()

    def test_preview_download_saved_as_jpeg_not_arw(self):
        result = te.download_asset(self.client, self.by_title["DSC07430.ARW"], self.dest)
        self.assertEqual(result.status, "downloaded", result.error)
        saved = self.dest / "2025-12-16" / "DSC07430.preview.JPG"
        self.assertTrue(saved.is_file())
        self.assertFalse((self.dest / "2025-12-16" / "DSC07430.ARW").exists())
        self.assertEqual(saved.stat().st_size, result.bytes_written)
        self.assertIn("JPEG ok", result.validation)
        self.assertIn("ILCE-6400", result.validation)
        self.assertEqual(list((self.dest / "2025-12-16").glob("*.part")), [])

    def test_raw_download_preserved_as_arw(self):
        result = te.download_asset(self.client, self.by_title["DSC07433.ARW"], self.dest)
        self.assertEqual(result.status, "downloaded", result.error)
        saved = self.dest / "2025-12-16" / "DSC07433.ARW"
        self.assertEqual(saved.read_bytes()[:4], b"II*\x00")
        self.assertEqual(saved.stat().st_size, 8192)
        self.assertIn("RAW", result.validation)

    def test_skip_existing(self):
        first = te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest)
        self.assertEqual(first.status, "downloaded")
        second = te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest)
        self.assertEqual(second.status, "skipped")
        self.assertIn("already downloaded", second.message)

    def test_conflict_keeps_existing_and_uses_suffix(self):
        (self.dest / "2025-12-16").mkdir(parents=True)
        existing = self.dest / "2025-12-16" / "DSC07432.JPG"
        existing.write_bytes(b"old content")
        options = te.DownloadOptions(skip_existing=False, overwrite_existing=False)
        result = te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest,
                                   options)
        self.assertEqual(result.status, "downloaded", result.error)
        self.assertEqual(existing.read_bytes(), b"old content")
        self.assertTrue((self.dest / "2025-12-16" / "DSC07432_1.JPG").is_file())

    def test_overwrite_replaces_existing(self):
        (self.dest / "2025-12-16").mkdir(parents=True)
        existing = self.dest / "2025-12-16" / "DSC07432.JPG"
        existing.write_bytes(b"old content")
        options = te.DownloadOptions(overwrite_existing=True)
        result = te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest,
                                   options)
        self.assertEqual(result.status, "downloaded", result.error)
        self.assertTrue(existing.read_bytes().startswith(b"\xff\xd8\xff"))

    def test_transient_failure_is_retried(self):
        self.camera.failures["i_DSC07432.JPG"] = 1  # first media request -> HTTP 503
        options = te.DownloadOptions(retries=2)
        result = te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest,
                                   options)
        self.assertEqual(result.status, "downloaded", result.error)
        self.assertEqual(result.attempts, 2)

    def test_truncated_transfer_fails_cleanly(self):
        self.camera.truncate.add("i_DSC07432.JPG")
        options = te.DownloadOptions(retries=0)
        result = te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest,
                                   options)
        self.assertEqual(result.status, "failed")
        self.assertIn("incomplete", result.error.lower())
        folder = self.dest / "2025-12-16"
        self.assertEqual(list(folder.glob("*.part")), [])
        self.assertFalse((folder / "DSC07432.JPG").exists())

    def test_jpeg_instead_of_raw_is_refused(self):
        self.camera.swap_jpeg_for_raw = True
        result = te.download_asset(self.client, self.by_title["DSC07433.ARW"], self.dest)
        self.assertEqual(result.status, "failed")
        self.assertIn("refusing", result.error.lower())
        folder = self.dest / "2025-12-16"
        self.assertFalse((folder / "DSC07433.ARW").exists())
        self.assertEqual(list(folder.glob("*.part")), [])

    def test_cancel_stops_download(self):
        cancel = __import__("threading").Event()
        cancel.set()
        result = te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest,
                                   cancel_event=cancel)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(list((self.dest / "2025-12-16").glob("*")), [])

    def test_progress_callback_reports_bytes(self):
        events = []
        te.download_asset(self.client, self.by_title["DSC07432.JPG"], self.dest,
                          progress_cb=lambda done, total: events.append((done, total)))
        self.assertTrue(events)
        done, total = events[-1]
        self.assertEqual(done, total)
        self.assertGreater(done, 0)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.camera = build_camera()
        self.client = SonyCameraClient(self.camera.host, self.camera.port, timeout=5)
        self.result = te.build_assets(self.client)
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name)

    def tearDown(self):
        self.client.close()
        self.camera.stop()
        self.tmp.cleanup()

    def test_runner_processes_all_pending_items(self):
        assets = te.filter_assets(self.result.assets, "all")
        queue = tq.TransferQueue(assets)
        events = []
        runner = tq.TransferRunner(self.client, queue, self.dest,
                                   on_event=lambda kind, payload: events.append(kind))
        stats = runner.run()
        self.assertEqual(stats.total, 4)
        self.assertEqual(stats.done, 4)
        self.assertEqual(stats.failed, 0)
        self.assertEqual(stats.pending, 0)
        self.assertEqual(events.count("file_started"), 4)
        self.assertEqual(events.count("file_finished"), 4)
        self.assertEqual(events[-1], "finished")

    def test_retry_failed_items(self):
        assets = te.filter_assets(self.result.assets, "all")
        queue = tq.TransferQueue(assets)
        self.camera.failures["i_DSC07432.JPG"] = 5  # more failures than retries
        runner = tq.TransferRunner(self.client, queue, self.dest,
                                   options=te.DownloadOptions(retries=0))
        stats = runner.run()
        self.assertEqual(stats.failed, 1)
        self.assertEqual(queue.requeue_failed(), 1)
        self.camera.failures["i_DSC07432.JPG"] = 0
        stats2 = tq.TransferRunner(self.client, queue, self.dest,
                                   options=te.DownloadOptions(retries=0)).run()
        self.assertEqual(stats2.failed, 0)
        self.assertEqual(stats2.done, 4)

    def test_cancel_marks_remaining_items_cancelled(self):
        assets = te.filter_assets(self.result.assets, "all")
        queue = tq.TransferQueue(assets)
        runner = tq.TransferRunner(self.client, queue, self.dest)
        runner.cancel()
        stats = runner.run()
        self.assertEqual(stats.cancelled, 4)
        self.assertEqual(list(self.dest.glob("*")), [])


class RegistryAndSettingsTests(unittest.TestCase):
    def test_registry_marks_only_verified_models_verified(self):
        verified = [s.model_id for s in camera_registry.REGISTRY if s.is_verified]
        self.assertEqual(verified, ["ILCE-6400"])
        for spec in camera_registry.REGISTRY:
            if spec.model_id != "ILCE-6400":
                self.assertFalse(spec.is_verified, f"{spec.model_id} must not be verified")
                self.assertIn("reported", spec.verification)

    def test_registry_lookup_aliases(self):
        self.assertEqual(camera_registry.lookup("ilce-6400").model_id, "ILCE-6400")
        self.assertEqual(camera_registry.lookup("DSC-RX100-M3").model_id, "DSC-RX100M3")
        self.assertIsNone(camera_registry.lookup("ILCE-9999"))

    def test_ssid_identification(self):
        model_id, spec = camera_registry.identify_from_ssid("DIRECT-EGE1:ILCE-6400")
        self.assertEqual(model_id, "ILCE-6400")
        self.assertIsNotNone(spec)
        self.assertTrue(camera_registry.is_sony_camera_ssid("DIRECT-abc:DSC-RX100M7"))
        self.assertFalse(camera_registry.is_sony_camera_ssid("DIRECT-abc:Canon-EOS"))
        self.assertFalse(camera_registry.is_sony_camera_ssid("MyHomeWiFi"))

    def test_build_capabilities_flags_unknown_models(self):
        class Device:
            model_id = "ILCE-9999"
            friendly_name = "ILCE-9999"
            manufacturer = "Sony Corporation"
        caps = camera_registry.build_capabilities(Device())
        self.assertEqual(caps.verification, camera_registry.UNVERIFIED)
        self.assertTrue(any("not in the verified camera registry" in w
                            for w in caps.warnings))

    def test_settings_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            loaded = settings.load_settings(path)
            self.assertEqual(loaded.import_mode, "all")
            self.assertTrue(loaded.destination)
            loaded.import_mode = "raw_jpeg"
            loaded.skip_existing = False
            loaded.destination = str(Path(tmp) / "out")
            settings.save_settings(loaded, path)
            again = settings.load_settings(path)
            self.assertEqual(again.import_mode, "raw_jpeg")
            self.assertFalse(again.skip_existing)
            self.assertEqual(again.destination, loaded.destination)

    def test_settings_tolerates_garbage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text('{"import_mode": 42, "skip_existing": "yes", "unknown": 1}')
            loaded = settings.load_settings(path)
            self.assertEqual(loaded.import_mode, "all")
            self.assertTrue(loaded.skip_existing)
            path.write_text("not json at all")
            self.assertEqual(settings.load_settings(path).import_mode, "all")


if __name__ == "__main__":
    unittest.main()
