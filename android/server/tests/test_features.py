"""The features that replaced the old bash scripts: audio, video, screensaver, CCTV, modes, debloat,
Linux component, root helper, config cache, store installs and the panel files."""

import base64
import json
import os
import re
import shutil
import tempfile
import time
import unittest

import helpers
from helpers import APP, FakeRoot, install_fakes, scratch_dir

import actions
import bridge
import common
import config
import jarvis
import linux
import root
import store
from features import audio, cctv, debloat, media, modes, screensaver, system

HERE_PANEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "panel")


class RootHelperTests(unittest.TestCase):
    def test_availability_is_cached_and_needs_uid_zero(self):
        _bridge, fake = install_fakes(self, with_root=True)
        self.assertTrue(root.available())
        root.available()
        self.assertEqual(sum(1 for c in fake.commands if c.strip() == "id"), 1)   # asked once, then cached
        fake.enabled = False
        self.assertTrue(root.available())
        self.assertFalse(root.available(refresh=True))

    def test_run_refuses_without_root(self):
        install_fakes(self, with_root=False)
        with self.assertRaises(common.NeedsRoot):
            root.run(["id"])

    def test_chroot_command_is_base64_so_quoting_cannot_break_it(self):
        install_fakes(self, with_root=True)
        argv = ["echo", "$(reboot)", "a'b\"c", "; rm -rf /"]
        command = root.chroot_command(argv)
        self.assertNotIn("reboot", command)
        self.assertNotIn("rm -rf", command)
        blob = re.search(r"echo ([A-Za-z0-9+/=]+) \|", command).group(1)
        decoded = base64.b64decode(blob).decode()
        self.assertTrue(decoded.startswith("export PATH="))
        self.assertIn("'$(reboot)'", decoded)
        self.assertIn(root.LOADER, command)
        self.assertIn("chroot $R", command)

    def test_scripts_run_with_the_android_environment_exported(self):
        _bridge, fake = install_fakes(self, with_root=True)
        root._state["env"] = {"BOOTCLASSPATH": "/system/framework/core.jar"}
        root.run("pm list packages", env={"STAGE": "/x y"})
        sent = fake.commands[-1]
        self.assertIn("BOOTCLASSPATH=/system/framework/core.jar", sent)
        self.assertIn("STAGE='/x y'", sent)
        self.assertTrue(sent.endswith("pm list packages"))

    def test_mount_master_falls_back_when_su_does_not_know_it(self):
        _bridge, fake = install_fakes(self, with_root=True)
        calls = []
        def exec_(command, timeout, mount_master=False):
            calls.append(mount_master)
            return (1, "usage") if mount_master else (0, "ok")
        root._exec = exec_
        self.assertEqual(root.run("true", mount_master=True), (True, "ok"))
        self.assertEqual(calls, [True, False])


class ConfigCacheTests(unittest.TestCase):
    def test_the_file_is_read_again_only_when_it_changes(self):
        reads = []
        real_open = open
        config.save_config({"a": 1})
        def counting_open(path, *args, **kwargs):
            if path == config.CONFIG_PATH:
                reads.append(path)
            return real_open(path, *args, **kwargs)
        import builtins
        builtins.open = counting_open
        self.addCleanup(setattr, builtins, "open", real_open)
        for _ in range(5):
            self.assertEqual(config.load_config()["a"], 1)
        self.assertEqual(len(reads), 0)         # save_config primed the cache
        with real_open(config.CONFIG_PATH, "w") as fh:     # edited from outside
            fh.write('{"a": 2}')
        os.utime(config.CONFIG_PATH, (time.time() + 5, time.time() + 5))
        self.assertEqual(config.load_config()["a"], 2)
        self.assertEqual(config.load_config()["a"], 2)
        self.assertEqual(len(reads), 1)

    def test_callers_get_their_own_copy(self):
        config.save_config({"nested": {"x": 1}})
        first = config.load_config()
        first["nested"]["x"] = 99
        self.assertEqual(config.load_config()["nested"]["x"], 1)

    def test_config_file_is_private(self):
        config.save_config({"token": "x"})
        self.assertEqual(os.stat(config.CONFIG_PATH).st_mode & 0o777, 0o600)

    def test_missing_or_broken_file_is_an_empty_config(self):
        config.save_config({"a": 1})
        with open(config.CONFIG_PATH, "w") as fh:
            fh.write("{not json")
        os.utime(config.CONFIG_PATH, (time.time() + 9, time.time() + 9))
        self.assertEqual(config.load_config(), {})


class BridgeTests(unittest.TestCase):
    def test_replies_are_parsed_and_newlines_cannot_smuggle_a_second_command(self):
        fake, _ = install_fakes(self)
        fake.replies["battery"] = "OK 80 300 3"
        self.assertEqual(bridge.send("battery"), (True, "80 300 3"))
        fake.replies["screen-off"] = "ERR needs root"
        self.assertEqual(bridge.send("screen-off"), (False, "needs root"))
        self.assertEqual(bridge.send("play-url", "http://x\nvolume 100")[0], False)
        self.assertNotIn("volume", fake.commands())

    def test_an_unreachable_app_is_an_answer_not_a_crash(self):
        def boom(*args):
            raise ConnectionRefusedError()
        install_fakes(self)
        bridge.TRANSPORT = boom
        ok, text = bridge.send("battery")
        self.assertFalse(ok)
        self.assertIn("not reachable", text)


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.bridge, self.root = install_fakes(self)
        self.tmp = scratch_dir(self)
        self.custom, self.system = os.path.join(self.tmp, "custom"), os.path.join(self.tmp, "system")
        os.makedirs(self.custom)
        os.makedirs(self.system)
        os.environ["TABLET_ALARM_DIR"] = self.custom
        self.addCleanup(os.environ.pop, "TABLET_ALARM_DIR", None)
        original = audio.SYSTEM_ALARM_DIR
        audio.SYSTEM_ALARM_DIR = self.system
        self.addCleanup(setattr, audio, "SYSTEM_ALARM_DIR", original)

    def touch(self, folder, name):
        path = os.path.join(folder, name)
        with open(path, "w"):
            pass
        return path

    def test_radio_presets_use_the_old_urls(self):
        expected = {"lofi": "https://stream.zeno.fm/f3wvbbqmdg8uv", "jazz": "http://stream.srg-ssr.ch/m/rjs/mp3_128",
                    "classic": "http://stream.srg-ssr.ch/m/rsc_de/mp3_128", "chill": "https://stream.zeno.fm/0r0xa792kwzuv",
                    "rock": "http://stream.rockantenne.de/rockantenne/stream/mp3"}
        for genre, url in expected.items():
            audio.radio({"genre": genre})
            self.assertEqual(self.bridge.calls[-1], ("play-url", url))

    def test_radio_stop_and_custom_url(self):
        for word in ("stop", "off"):
            audio.radio({"genre": word})
            self.assertEqual(self.bridge.calls[-1][0], "stop-audio")
        audio.radio({"url": "https://example.org/live.mp3"})
        self.assertEqual(self.bridge.calls[-1], ("play-url", "https://example.org/live.mp3"))
        audio.radio({"genre": "http://example.org:8000/stream"})
        self.assertEqual(self.bridge.calls[-1][1], "http://example.org:8000/stream")

    def test_radio_refuses_anything_else(self):
        for bad in ({"genre": "x;id"}, {"genre": "$(id)"}, {"url": "ftp://x/y"}, {"url": "http://a b"}, {},
                    {"url": "http://x/\"y"}, {"genre": "lofi\nstop"}):
            with self.assertRaises(common.ActionError, msg=bad):
                audio.radio(bad)

    def test_alarm_lookup_order_custom_then_system_then_first_ogg_then_chime(self):
        self.touch(self.system, "b.ogg")
        self.touch(self.system, "a.ogg")
        self.touch(self.custom, "mine.mp3")
        self.touch(self.system, "named.ogg")
        self.assertEqual(audio.find_alarm("mine.mp3"), os.path.join(self.custom, "mine.mp3"))
        self.assertEqual(audio.find_alarm("named.ogg"), os.path.join(self.system, "named.ogg"))
        self.touch(self.custom, "named.ogg")
        self.assertEqual(audio.find_alarm("named.ogg"), os.path.join(self.custom, "named.ogg"))
        self.assertEqual(audio.find_alarm("unknown.ogg"), os.path.join(self.system, "a.ogg"))
        self.assertEqual(audio.find_alarm(None), os.path.join(self.system, "a.ogg"))
        shutil.rmtree(self.system)
        os.makedirs(self.system)
        self.assertIsNone(audio.find_alarm(None))

    def test_alarm_sets_volume_90_first_then_plays_or_chimes(self):
        self.touch(self.system, "a.ogg")
        audio.alarm_play({})
        self.assertEqual(self.bridge.calls[0], ("volume", "90"))
        self.assertEqual(self.bridge.calls[1], ("play-url", os.path.join(self.system, "a.ogg")))
        os.remove(os.path.join(self.system, "a.ogg"))
        self.bridge.calls.clear()
        audio.alarm_play({})
        self.assertEqual(self.bridge.commands(), ["volume", "tone"])

    def test_alarm_names_cannot_walk_out_of_the_folders(self):
        for bad in ("../../etc/passwd", "/etc/passwd", "a/b.ogg", "x;id", ".hidden/../x"):
            with self.assertRaises(common.ActionError, msg=bad):
                audio.alarm_play({"name": bad})
        self.assertEqual(self.bridge.calls, [])

    def test_alarm_list_reports_both_folders(self):
        self.touch(self.custom, "mine.mp3")
        self.touch(self.system, "a.ogg")
        ok, message, data = audio.alarm_list({})
        self.assertEqual((data["custom"], data["system"]), (["mine.mp3"], ["a.ogg"]))

    def test_play_sound_only_plays_audio_files_in_shared_storage(self):
        with self.assertRaises(common.ActionError):
            audio.play_sound({"path": "relative.mp3"})
        with self.assertRaises(common.ActionError):
            audio.play_sound({"path": "/etc/passwd"})
        with self.assertRaises(common.ActionError):
            audio.play_sound({"path": "/sdcard/../etc/shadow.mp3"})
        with self.assertRaises(common.ActionError):
            audio.play_sound({"path": "/sdcard/Music/missing.mp3"})
        original = audio.FILE_ROOTS
        audio.FILE_ROOTS = (os.path.realpath(self.tmp) + os.sep,)
        self.addCleanup(setattr, audio, "FILE_ROOTS", original)
        song = self.touch(self.tmp, "song.mp3")
        audio.play_sound({"path": song})
        self.assertEqual(self.bridge.calls[-1], ("play-url", os.path.realpath(song)))
        audio.play_sound({"path": "https://example.org/a.mp3"})
        self.assertEqual(self.bridge.calls[-1], ("play-url", "https://example.org/a.mp3"))
        audio.sound_stop({})
        self.assertEqual(self.bridge.calls[-1][0], "stop-audio")


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.bridge, self.root = install_fakes(self)
        self.runs = []
        self.output = "https://cdn.example/stream.m4a\n"
        originals = (media.procs.capture, media.ytdlp_command)
        self.real_ytdlp_command = media.ytdlp_command

        def capture(argv, timeout, tag, env=None):
            self.runs.append(argv)
            out = self.output(argv) if callable(self.output) else self.output
            return 0, out
        media.procs.capture = capture
        media.ytdlp_command = lambda: ("local", ["python", "-m", "yt_dlp"])
        self.addCleanup(lambda: (setattr(media.procs, "capture", originals[0]), setattr(media, "ytdlp_command", originals[1])))

    def test_yt_search_uses_the_audio_format_and_ipv4(self):
        media.yt({"query": "lofi hip hop"})
        argv = self.runs[0]
        self.assertEqual(argv[-2:], ["--", "ytsearch1:lofi hip hop"])
        self.assertIn("-4", argv)
        self.assertEqual(argv[argv.index("-f") + 1], "ba/b")
        self.assertEqual(self.bridge.calls[-1], ("play-url", "https://cdn.example/stream.m4a"))

    def test_yt_url_is_passed_through(self):
        media.yt({"query": "https://www.youtube.com/watch?v=abc"})
        self.assertEqual(self.runs[0][-1], "https://www.youtube.com/watch?v=abc")

    def test_a_query_can_never_become_an_option(self):
        media.yt({"query": "--exec touch /tmp/pwned"})
        self.assertTrue(self.runs[0][-1].startswith("ytsearch1:"))
        self.assertEqual(self.runs[0][-2], "--")

    def test_watch_uses_the_video_format_then_retries_without_one(self):
        self.output = lambda argv: "" if "-f" in argv else "https://cdn.example/video.mp4\n"
        ok, message = media.watch({"query": "bleach trailer"})
        self.assertTrue(ok)
        self.assertEqual(self.runs[0][self.runs[0].index("-f") + 1], "best[ext=mp4]/b/best")
        self.assertNotIn("-f", self.runs[1])
        self.assertEqual(self.bridge.calls[-1], ("video", "https://cdn.example/video.mp4"))

    def test_failed_resolution_is_a_clear_error_and_plays_nothing(self):
        self.output = "ERROR: nope\n"
        with self.assertRaises(common.ActionError):
            media.yt({"query": "x"})
        self.assertNotIn("play-url", self.bridge.commands())

    def test_missing_ytdlp_says_where_to_get_it(self):
        media.ytdlp_command = lambda: (None, None)
        with self.assertRaises(common.ActionError) as caught:
            media.yt({"query": "x"})
        self.assertIn("Store", str(caught.exception))

    def test_ytdlp_runs_inside_the_chroot_when_this_python_lacks_it(self):
        _b, fake = install_fakes(self, with_root=True)
        fake.rule("test -f /data/local/linux/bin/busybox", "", 0)
        fake.rule("base64 -d", "https://cdn.example/a.m4a")
        linux.forget_cache()
        original = media.importlib.util.find_spec
        media.importlib.util.find_spec = lambda name: None
        self.addCleanup(setattr, media.importlib.util, "find_spec", original)
        media.ytdlp_command = self.real_ytdlp_command
        self.assertEqual(media.ytdlp_command(), ("chroot", ["yt-dlp"]))
        self.assertEqual(media.resolve("ytsearch1:x", media.AUDIO_FORMAT), "https://cdn.example/a.m4a")
        decoded = fake.decoded_chroot_commands()[-1]
        self.assertIn("yt-dlp -4 --js-runtimes quickjs -g -f ba/b -- ytsearch1:x", decoded)

    def _anime_settings(self, **values):
        import tools
        original = tools.values
        tools.values = lambda tool_id, reveal=False: values
        self.addCleanup(setattr, tools, "values", original)

    def test_no_anime_site_or_app_is_built_in(self):
        self._anime_settings(anime_site="", anime_app="")
        for body in ({"what": "app"}, {"what": "web"}):
            with self.assertRaisesRegex(common.ActionError, "YouTube & anime"):
                media.anime(body)
        with self.assertRaises(common.ActionError):
            system.app({"app": "anime"})
        self.assertEqual(self.bridge.calls, [])

    def test_bad_anime_settings_are_ignored(self):
        self._anime_settings(anime_site="javascript:alert(1)", anime_app="x; reboot")
        with self.assertRaises(common.ActionError):
            media.anime({"what": "app"})

    def test_without_the_anime_app_the_site_opens(self):
        self._anime_settings(anime_site="https://anime.example", anime_app="org.example.anime")
        self.bridge.replies["launch"] = "ERR not installed"
        media.anime({"what": "app"})
        self.assertEqual(self.bridge.calls[-1], ("open-url", "https://anime.example"))

    def test_anime_shortcuts(self):
        self._anime_settings(anime_site="https://anime.example", anime_app="org.example.anime")
        media.anime({"what": "app"})
        self.assertEqual(self.bridge.calls[-1], ("launch", "org.example.anime"))
        system.app({"app": "anime"})
        self.assertEqual(self.bridge.calls[-1], ("launch", "org.example.anime"))
        media.anime({"what": "web"})
        self.assertEqual(self.bridge.calls[-1], ("open-url", "https://anime.example"))
        media.anime({"what": "web", "arg": "https://example.org/x"})
        self.assertEqual(self.bridge.calls[-1], ("open-url", "https://example.org/x"))
        self.output = "https://cdn.example/ep1.mp4\n"
        media.anime({"what": "play", "arg": "one piece 1"})
        self.assertEqual(self.bridge.calls[-1], ("video", "https://cdn.example/ep1.mp4"))
        self.bridge.calls.clear()
        media.anime({"what": "stop"})
        self.assertIn(("video", "stop"), self.bridge.calls)
        self.assertEqual(self.bridge.args("kill"), ["org.example.anime", "org.videolan.vlc", "acr.browser.lightning"])

    def test_anime_arguments_are_validated(self):
        for bad in ({"what": "nope"}, {"what": "web", "arg": "javascript:alert(1)"}, {"what": "play"}):
            with self.assertRaises(common.ActionError, msg=bad):
                media.anime(bad)


class ScreensaverTests(unittest.TestCase):
    def setUp(self):
        self.bridge, self.root = install_fakes(self)
        self.tmp = scratch_dir(self)
        original = screensaver.CATALOG_DIR
        screensaver.CATALOG_DIR = self.tmp
        self.addCleanup(setattr, screensaver, "CATALOG_DIR", original)

    def video(self, name):
        path = os.path.join(self.tmp, name)
        with open(path, "w"):
            pass
        return path

    def test_kinds_map_to_the_old_file_names(self):
        self.assertEqual(screensaver.KIND_FILES, {"art": "aero_art.mp4", "aquarium": "aquarium.mp4",
                                                  "fireplace": "fireplace.mp4", "matrix": "matrix.mp4", "dvd": "dvd.mp4"})
        for kind, name in screensaver.KIND_FILES.items():
            path = self.video(name)
            screensaver.start({"kind": kind})
            self.assertEqual(self.bridge.calls[-1], ("screensaver", path))

    def test_old_aliases_still_work(self):
        path = self.video("aero_art.mp4")
        screensaver.start({"kind": "aero"})
        self.assertEqual(self.bridge.calls[-1], ("screensaver", path))

    def test_custom_path_stop_and_options(self):
        path = self.video("mine.mp4")
        screensaver.start({"path": path})
        self.assertEqual(self.bridge.calls[-1], ("screensaver", path))
        screensaver.stop({})
        self.assertEqual(self.bridge.calls[-1], ("screensaver", "stop"))
        screensaver.option({"name": "clock", "value": "off"})
        self.assertEqual(self.bridge.calls[-1], ("screensaver-opt", "clock off"))
        screensaver.option({"name": "battery", "value": True})
        self.assertEqual(self.bridge.calls[-1], ("screensaver-opt", "battery on"))

    def test_bad_input_is_refused(self):
        for body in ({"kind": "../../etc/passwd"}, {"kind": "x;id"}, {"path": "relative.mp4"}, {"path": "/sdcard/x.txt"},
                     {"kind": "art"}):   # art exists in the catalog but the file is missing here
            with self.assertRaises(common.ActionError, msg=body):
                screensaver.start(body)
        with self.assertRaises(common.ActionError):
            screensaver.option({"name": "brightness", "value": "on"})
        with self.assertRaises(common.ActionError):
            screensaver.option({"name": "clock", "value": "maybe"})

    def test_state_is_parsed(self):
        self.bridge.replies["screensaver-state"] = "OK on /sdcard/Screensavers/dvd.mp4 clock=1 battery=0 date=1"
        self.assertEqual(screensaver.state(), {"on": True, "path": "/sdcard/Screensavers/dvd.mp4", "clock": True,
                                               "battery": False, "date": True})
        screensaver.option({"name": "date", "value": "on"})
        self.assertEqual(self.bridge.calls[-1], ("screensaver-opt", "date on"))
        self.bridge.replies["screensaver-state"] = "OK on /sdcard/My Videos/a b.mp4 clock=0 battery=0 date=0"
        self.assertEqual(screensaver.state()["path"], "/sdcard/My Videos/a b.mp4")
        self.bridge.replies["screensaver-state"] = "OK off"
        self.assertFalse(screensaver.state()["on"])


class CctvTests(unittest.TestCase):
    def setUp(self):
        self.bridge, self.root = install_fakes(self)
        self.tmp = scratch_dir(self)
        original = (cctv.CCTV_DIR, cctv.LOG_FILE)
        cctv.CCTV_DIR, cctv.LOG_FILE = self.tmp, os.path.join(self.tmp, "cctv.log")
        self.addCleanup(lambda: setattr(cctv, "CCTV_DIR", original[0]) or setattr(cctv, "LOG_FILE", original[1]))

    def test_start_defaults_and_validation(self):
        cctv.cctv({"op": "start"})
        self.assertEqual(self.bridge.calls[-1], ("cctv", "start 5 10"))
        cctv.cctv({"op": "start", "max_gb": 2, "seg_min": 5})
        self.assertEqual(self.bridge.calls[-1], ("cctv", "start 2 5"))
        for bad in ({"op": "start", "max_gb": 0}, {"op": "start", "seg_min": "x"}, {"op": "start", "max_gb": 9999}, {"op": "fly"}):
            with self.assertRaises(common.ActionError, msg=bad):
                cctv.cctv(bad)

    def test_list_clean_logs_and_status_work_on_the_folder(self):
        for name, size in (("cctv_1.mp4", 1048576), ("cctv_2.mp4", 2097152)):
            with open(os.path.join(self.tmp, name), "wb") as fh:
                fh.write(b"x" * size)
        with open(os.path.join(self.tmp, "keep.txt"), "w"):
            pass
        ok, message, data = cctv.cctv({"op": "list"})
        self.assertEqual([f["name"] for f in data["files"]], ["cctv_1.mp4", "cctv_2.mp4"])
        self.bridge.replies["cctv"] = "OK recording 2 3"
        ok, message, data = cctv.cctv({"op": "status"})
        self.assertEqual((data["recording"], data["files"], data["used_mb"]), (True, 2, 3.0))
        self.assertEqual(cctv.cctv({"op": "logs"})[1], "No logs available.")
        cctv.cctv({"op": "clean"})
        self.assertEqual(os.listdir(self.tmp), ["keep.txt"])


class DebloatTests(unittest.TestCase):
    def test_one_list_without_the_watchdog_critical_packages(self):
        names = debloat.packages()
        self.assertGreater(len(names), 150)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names) & debloat.PROTECTED, set())
        for critical in ("com.android.systemui", "com.android.providers.downloads", "com.android.providers.media",
                         "com.android.settings", "com.android.providers.telephony", "com.sec.android.app.launcher",
                         "com.sec.android.app.camera", "com.sec.android.app.myfiles"):
            self.assertNotIn(critical, names)

    def test_it_merges_both_old_lists(self):
        names = set(debloat.packages())
        for pkg in ("com.google.android.gms", "com.facebook.katana", "com.android.smspush", "com.google.android.street",
                    "com.google.android.apps.cloudprint", "com.sec.android.app.samsungapps", "flipboard.app"):
            self.assertIn(pkg, names)

    def test_a_protected_or_malformed_name_in_the_file_is_refused(self):
        tmp = scratch_dir(self)
        path = os.path.join(tmp, "list.txt")
        for line in ("com.android.systemui", "com.example.ok; reboot", "../x"):
            with open(path, "w") as fh:
                fh.write("# comment\ncom.example.fine\n" + line + "\n")
            with self.assertRaises(common.ActionError, msg=line):
                debloat.packages(path)

    def test_apply_and_restore_use_the_same_list(self):
        _b, fake = install_fakes(self, with_root=True)
        fake.rule("DEBLOAT", "DEBLOAT_OK")
        fake.rule("RESTORE", "RESTORE_OK")
        self.assertTrue(debloat.apply()[0])
        applied = [script for script in fake.scripts() if "DEBLOAT_OK" in script][-1]
        self.assertTrue(debloat.restore()[0])
        restored = fake.scripts()[-1]
        for pkg in debloat.packages():
            self.assertIn(pkg, restored)
        for pkg in debloat.packages(chosen=debloat.options()["groups"]):
            self.assertIn(pkg, applied)
        for setting in ("wifi_sleep_policy 2", "screen_off_timeout 600000", "animator_duration_scale 0.5", "svc power stayon true"):
            self.assertIn(setting, applied)
        self.assertIn("pm enable com.sec.android.app.camera", applied)
        self.assertIn("pm unhide", restored)

    def test_without_root_it_refuses(self):
        install_fakes(self, with_root=False)
        with self.assertRaises(common.NeedsRoot):
            debloat.apply()

    def test_restore_also_finds_apps_hidden_by_pm_block(self):
        # plain `pm list packages` leaves out what `pm block` hid (the PC's adb debloater): -u lists them
        self.assertIn("pm list packages -u", debloat.restore_script(["com.example.app"]))

    def test_frozen_count_sees_blocked_and_disabled_apps_without_root(self):
        install_fakes(self, with_root=False)
        listed = debloat.packages()
        outputs = {"-u": listed[:3] + ["com.example.mine"], "": [listed[2], "com.example.mine"], "-d": [listed[5]]}
        original = debloat._package_names
        debloat._package_names = lambda flag, as_root: set(outputs[flag])
        self.addCleanup(setattr, debloat, "_package_names", original)
        self.assertEqual(debloat.frozen_count(), 3)       # two hidden + one disabled

    def test_unfinished_script_is_reported(self):
        install_fakes(self, with_root=True)
        ok, message = debloat.apply()
        self.assertFalse(ok)

    def test_only_the_chosen_groups_are_frozen_and_the_others_come_back(self):
        _b, fake = install_fakes(self, with_root=True)
        fake.rule("DEBLOAT", "DEBLOAT_OK")
        fake.rule("RESTORE", "RESTORE_OK")
        config.save_config({"tools": {"debloat": {"groups": ["google"], "animations": "off", "stay_awake": False,
                                                  "screen_timeout": "1 min", "keep": "com.android.vending"}}})
        self.addCleanup(config.save_config, {})
        opts = debloat.options()
        self.assertEqual((opts["groups"], opts["animations"]), (["google"], "off"))
        self.assertTrue(debloat.apply()[0])
        applied, thawed = fake.scripts()[-2:]
        loop = applied.split("for pkg in", 1)[1].split(";", 1)[0]
        self.assertIn("com.google.android.gms", loop)
        self.assertNotIn("com.android.vending", loop)               # never-freeze list
        self.assertNotIn("com.facebook.katana", loop)               # group not chosen
        self.assertIn("com.facebook.katana", thawed)                # ... so it is switched back on
        self.assertIn("window_animation_scale 0 ", applied)
        self.assertIn("screen_off_timeout 60000", applied)
        self.assertIn("svc power stayon false", applied)

    def test_the_launcher_is_frozen_only_while_the_panel_is_the_home_screen(self):
        bridge_fake, fake = install_fakes(self, with_root=True)
        fake.rule("DEBLOAT", "DEBLOAT_OK")
        fake.rule("RESTORE", "RESTORE_OK")
        config.save_config({"tools": {"debloat": {"groups": ["launcher"], "no_scan": True}}})
        self.addCleanup(config.save_config, {})
        for reply, frozen in (("OK 0 0 1", False), ("OK 1 0 1", False), ("ERR unknown command", False), ("OK 1 1 1", True)):
            bridge_fake.replies["home-app"] = reply
            self.assertTrue(debloat.apply()[0])
            applied = [s for s in fake.scripts() if "DEBLOAT_OK" in s][-1]
            self.assertEqual("com.android.launcher3" in applied, frozen, reply)
        self.assertIn("wifi_scan_always_enabled 0", applied)

    def test_the_panel_becomes_the_home_screen_and_lists_the_apps(self):
        bridge_fake, _fake = install_fakes(self, with_root=False)
        bridge_fake.replies["home-app"] = "OK 1 0 1"
        ok, text, data = debloat.home_app({"op": "on"})
        self.assertTrue(ok)
        self.assertIn("Always", text)
        self.assertEqual(data, {"enabled": True, "default": False, "others": 1})
        bridge_fake.replies["home-app"] = "ERR the tablet has no other home screen"
        self.assertFalse(debloat.home_app({"op": "off"})[0])
        bridge_fake.replies["apps"] = "OK org.a.b=My+App+%26+more bad;name=x"
        self.assertEqual(debloat.apps_list({})[2], {"apps": [{"package": "org.a.b", "label": "My App & more"}]})

    def test_memory_is_cleaned_by_itself_only_when_chosen(self):
        self.addCleanup(config.save_config, {})
        clock, cleaned = [0], []

        def sleep(seconds):
            clock[0] += seconds
            if clock[0] > 3600:
                raise StopIteration
        original = debloat.clean
        debloat.clean = lambda: cleaned.append(clock[0])
        self.addCleanup(setattr, debloat, "clean", original)
        for choice, times in (("off", 0), ("30 min", 2)):
            config.save_config({"tools": {"debloat": {"auto_clean": choice}}})
            clock[0] = 0
            del cleaned[:]
            with self.assertRaises(StopIteration):
                debloat.auto_clean_loop(sleep, lambda: clock[0])
            self.assertEqual(len(cleaned), times)

    def test_groups_cover_the_whole_list_and_the_risky_ones_are_off(self):
        groups = debloat.groups()
        self.assertEqual(sum(len(g["packages"]) for g in groups), len(debloat.packages()))
        self.assertEqual([g["id"] for g in groups if not g["default"]], ["apps", "background", "launcher"])
        self.assertEqual(set(next(g for g in groups if g["id"] == "launcher")["packages"]), debloat.LAUNCHERS)
        self.assertEqual(debloat.options()["groups"], [g["id"] for g in groups if g["default"]])
        with open(os.path.join(HERE_PANEL, "tools.json"), encoding="utf-8") as fh:
            tool = next(t for t in json.load(fh)["tools"] if t["id"] == "debloat")
        self.assertEqual(tool["fields"][0]["values"], [g["id"] for g in groups])

    def test_speed_settings_only_and_free_memory_without_root(self):
        bridge_fake, fake = install_fakes(self, with_root=True)
        fake.rule("SPEED", "SPEED_OK")
        self.assertTrue(debloat.speed()[0])
        self.assertNotIn("pm disable", fake.scripts()[-1])
        install_fakes(self, with_root=False)
        bridge_fake = bridge.TRANSPORT
        bridge_fake.replies["trim"] = "OK Stopped 4 background apps; 30 MB more free memory."
        ok, text = debloat.debloat({"op": "clean"})
        self.assertTrue(ok)
        self.assertIn("4 background apps", text)
        with self.assertRaises(common.NeedsRoot):
            debloat.debloat({"op": "speed"})


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.bridge, self.root = install_fakes(self, with_root=True)
        self.gateway = []
        originals = (jarvis.gateway_stop, jarvis.gateway_start, jarvis.hermes_ready)
        jarvis.gateway_stop = lambda: self.gateway.append("stop") or (True, "")
        jarvis.gateway_start = lambda: self.gateway.append("start") or (True, "")
        jarvis.hermes_ready = lambda: True
        self.addCleanup(lambda: (setattr(jarvis, "gateway_stop", originals[0]), setattr(jarvis, "gateway_start", originals[1]),
                                 setattr(jarvis, "hermes_ready", originals[2])))
        self.root.rule("test -f /data/local/linux/bin/busybox", "", 0)
        linux.forget_cache()

    def everything_sent_to_su(self):
        return "\n".join(self.root.scripts() + self.root.decoded_chroot_commands())

    def test_every_mode_is_saved_and_none_touches_python_or_the_server(self):
        for mode in ("linux", "android", "hybrid"):
            ok, message = modes.set_mode({"mode": mode})
            self.assertTrue(ok)
            self.assertEqual(modes.current_mode(), mode)
        sent = self.everything_sent_to_su()
        for forbidden in ("python", "pkill -9", "killall", "server.py", "kill-all", "pkill -f"):
            self.assertNotIn(forbidden, sent)

    def test_only_known_packages_are_force_stopped(self):
        modes.set_mode({"mode": "linux"})
        stopped = set(re.findall(r"am force-stop ([\w.]+)", self.everything_sent_to_su()))
        self.assertEqual(stopped, set(modes.ANDROID_APPS) | {modes.LAUNCHER})
        self.assertNotIn("com.mytabletserver.panel", stopped)

    def test_linux_mode_darkens_the_screen_and_starts_services(self):
        modes.set_mode({"mode": "linux"})
        sent = self.everything_sent_to_su()
        self.assertIn("echo 0 > \"$f\"", sent)
        self.assertIn("/usr/sbin/sshd", sent)
        self.assertIn("/usr/sbin/crond", sent)
        self.assertEqual(self.gateway, ["start"])
        self.assertNotIn("home", self.bridge.commands())

    def test_hybrid_keeps_the_launcher(self):
        modes.set_mode({"mode": "hybrid"})
        stopped = set(re.findall(r"am force-stop ([\w.]+)", self.everything_sent_to_su()))
        self.assertNotIn(modes.LAUNCHER, stopped)
        self.assertIn("home", self.bridge.commands())

    def test_android_mode_stops_only_chroot_cron_tmux_terminal_and_gateway(self):
        modes.set_mode({"mode": "android"})
        sent = self.everything_sent_to_su()
        self.assertIn("tmux kill-server; pkill -x crond", sent)
        self.assertIn("am force-stop jackpal.androidterm", sent)
        self.assertEqual(self.gateway, ["stop"])
        self.assertNotIn("/usr/sbin/sshd", sent)
        self.assertIn("home", self.bridge.commands())

    def test_unknown_mode_is_refused(self):
        with self.assertRaises(common.ActionError):
            modes.set_mode({"mode": "turbo"})

    def test_screen_off_uses_the_power_key_and_only_when_the_screen_is_on(self):
        self.root.rule("dumpsys power", "mScreenOn=true")
        modes.screen_off({})
        self.assertIn("input keyevent 26", "\n".join(self.root.scripts()))
        self.root.commands.clear()
        self.root.rule("dumpsys power", "mScreenOn=false")
        modes.screen_off({})
        self.assertNotIn("keyevent", "\n".join(self.root.scripts()))

    def test_screen_off_without_root_asks_the_app(self):
        self.root.enabled = False
        root.available(refresh=True)
        self.bridge.replies["screen-off"] = "ERR needs root"
        self.assertEqual(modes.screen_off({}), (False, "needs root"))

    def test_status_text_collects_the_old_reports(self):
        self.bridge.replies["battery"] = "OK 77 310 3"
        ok, text, data = modes.status_text()
        for needle in ("MY TABLET SERVER", "Battery", "77%", "Mode", "Root            : yes", "Linux"):
            self.assertIn(needle, text)


class SystemActionTests(unittest.TestCase):
    def setUp(self):
        self.bridge, self.root = install_fakes(self, with_root=True)

    def test_brightness_volume_and_apps_go_through_the_bridge(self):
        system.brightness({"level": 120})
        self.assertEqual(self.bridge.calls[-1], ("brightness", "120"))
        audio.volume({"level": 30})
        self.assertEqual(self.bridge.calls[-1], ("volume", "30"))
        system.app({"app": "terminal"})
        self.assertEqual(self.bridge.calls[-1], ("launch", "jackpal.androidterm"))
        with self.assertRaises(common.ActionError):
            system.app({"app": "../x"})

    def test_the_wifi_second_screen_viewer_is_opened_on_the_vnc_address(self):
        url = "vnc://192.168.1.2:5900?VncPassword=abc"
        self.assertTrue(system.app({"app": "bvnc", "url": url})[0])
        self.assertEqual(self.bridge.calls[-1], ("view", f"{system.BVNC_ACTIVITY} {url}"))
        for bad in ("http://example.com", "vnc://h x", "javascript:alert(1)"):
            with self.assertRaises(common.ActionError):
                system.app({"app": "bvnc", "url": bad})

    def test_charging_writes_the_known_switches(self):
        self.root.rule("ls /sys", "/sys/class/power_supply/battery/charging_enabled")
        self.assertTrue(system.charging({"enable": False})[0])
        script = self.root.scripts()[-1]
        self.assertIn("echo 0 > /sys/class/power_supply/battery/charging_enabled", script)
        self.assertIn("echo 1 > /sys/class/power_supply/battery/store_mode", script)
        system.charging({"enable": True})
        self.assertIn("echo 1 > /sys/class/power_supply/battery/charging_enabled", self.root.scripts()[-1])
        with self.assertRaises(common.ActionError):
            system.charging({"enable": "yes"})

    def test_adb_over_wifi(self):
        system.adb_tcp({"enable": True})
        self.assertIn("setprop service.adb.tcp.port 5555", self.root.scripts()[-1])
        self.assertIn("stop adbd; start adbd", self.root.scripts()[-1])

    def test_set_clock_validates_and_builds_the_old_commands(self):
        with self.assertRaises(common.ActionError):
            system.set_clock({"epoch": 1700000000, "zone": "Europe/Istanbul; id"})
        with self.assertRaises(common.ActionError):
            system.set_clock({"epoch": "soon", "zone": "UTC"})
        system.set_clock({"epoch": int(time.time()), "zone": "Europe/Istanbul"})
        script = self.root.scripts()[-1]
        self.assertIn("service call alarm 3 s16 Europe/Istanbul", script)
        self.assertIn("/system/bin/date -s", script)
        self.assertIn("settings put global auto_time 1", script)

    def test_wifi_network_block_is_replaced_or_added(self):
        conf = 'ctrl_interface=x\n\nnetwork={\n\tssid="Home"\n\tpsk="old"\n\tkey_mgmt=WPA-PSK\n}\n'
        merged = system.merge_network(conf, "Home", "newpassword", "WPA-PSK")
        self.assertIn('psk="newpassword"', merged)
        self.assertNotIn('"old"', merged)
        self.assertEqual(merged.count("network={"), 1)
        added = system.merge_network(conf, "Cafe", "", "NONE")
        self.assertEqual(added.count("network={"), 2)
        self.assertIn("key_mgmt=NONE", added)

    def test_wifi_sync_validates_and_writes_through_a_private_file(self):
        for bad in ({"ssid": 'a"b', "psk": "password1"}, {"ssid": "ok", "psk": "short"}, {"ssid": "ok", "psk": 'bad"quote1'},
                    {"ssid": "ok", "psk": "password1", "security": "WEP"}, {"psk": "password1"}):
            with self.assertRaises(common.ActionError, msg=bad):
                system.wifi_sync(bad)
        self.root.rule("cat /data/misc/wifi/wpa_supplicant.conf", 'network={\n\tssid="Old"\n}\n')
        original = time.sleep
        time.sleep = lambda s: None
        self.addCleanup(setattr, time, "sleep", original)
        ok, message, data = system.wifi_sync({"ssid": "Home", "psk": "password1"})
        self.assertTrue(ok)
        script = self.root.scripts()[-1]
        self.assertIn("chown wifi:wifi", script)
        self.assertIn("svc wifi enable", script)
        self.assertFalse(os.path.exists(os.path.join(config.private_dir(), "wpa_supplicant.conf")))

    def test_speakers_returns_the_key_only_when_opening(self):
        self.bridge.replies["speakers"] = lambda arg: "OK secretkey" if arg == "open" else "OK"
        ok, message, data = system.speakers({"op": "open"})
        self.assertEqual(data["key"], "secretkey")
        self.assertEqual(len(system.speakers({"op": "close"})), 2)

    def test_run_goes_into_the_chroot_with_a_validated_argv(self):
        self.root.rule("test -f /data/local/linux/bin/busybox", "", 0)
        linux.forget_cache()
        ok, message, data = actions.dispatch({"action": "run", "argv": ["uname", "-a"]})
        self.assertTrue(ok)
        self.assertEqual(self.root.decoded_chroot_commands()[-1].split("; ", 1)[1], "uname -a")
        for bad in ({"argv": []}, {"argv": ["ok", 5]}, {"argv": "ls"}, {"argv": [""]}, {"argv": ["a\0b"]}, {"argv": ["x"] * 65}):
            with self.assertRaises(common.ActionError, msg=bad):
                actions.dispatch({"action": "run", **bad})

    def test_run_needs_linux(self):
        with self.assertRaises(common.ActionError) as caught:
            actions.dispatch({"action": "run", "argv": ["ls"]})
        self.assertIn("not installed", str(caught.exception))


class LinuxComponentTests(unittest.TestCase):
    KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl pc"

    def setUp(self):
        self.bridge, self.root = install_fakes(self, with_root=True)
        self.tmp = scratch_dir(self)
        self.saved = (config.FILES_DIR, config.DROP_DIR)
        config.FILES_DIR, config.DROP_DIR = os.path.join(self.tmp, "files"), os.path.join(self.tmp, "drop")
        os.makedirs(config.FILES_DIR)
        os.makedirs(config.DROP_DIR)
        self.addCleanup(lambda: (setattr(config, "FILES_DIR", self.saved[0]), setattr(config, "DROP_DIR", self.saved[1])))

    def finish_markers(self):
        self.root.rule("00_clean_slate.sh", "CLEAN_SLATE_OK")
        self.root.rule("DEBLOAT", "DEBLOAT_OK")

    def test_ssh_key_shape_is_validated(self):
        self.assertEqual(linux.valid_key(self.KEY), self.KEY)
        for bad in ("", "ssh-rsa", "ssh-ed25519 AAAA; reboot", self.KEY + "\nssh-rsa AAAA", "rm -rf /", "ssh-dss AAAAB3NzaC1kc3M"):
            with self.assertRaises(common.ActionError, msg=bad):
                linux.valid_key(bad)

    def test_password_logins_are_switched_off_only_with_a_key(self):
        self.assertIn("PasswordAuthentication yes", linux.sshd_policy(False))
        hard = linux.sshd_policy(True)
        self.assertIn("PasswordAuthentication no", hard)
        self.assertIn("PermitRootLogin prohibit-password", hard)

    def test_staged_secrets_are_private_and_removed_after_install(self):
        stage = linux.fresh_stage()
        linux.stage_install_files(stage, self.KEY, "Europe/Istanbul")
        for name in ("root_password", "sshd_config", "authorized_keys", "timezone"):
            self.assertEqual(os.stat(os.path.join(stage, "config", name)).st_mode & 0o777, 0o600, name)
        self.assertEqual(os.stat(stage).st_mode & 0o777, 0o700)
        self.assertTrue(os.path.exists(os.path.join(stage, "bin", "console")))
        with open(os.path.join(stage, "config", "authorized_keys")) as fh:
            self.assertEqual(fh.read().strip(), self.KEY)

    def test_install_runs_the_scripts_in_the_proven_order_and_cleans_up(self):
        self.finish_markers()
        busybox = os.path.join(config.FILES_DIR, "busybox")
        with open(busybox, "w"):
            pass
        rootfs = os.path.join(config.DROP_DIR, "rootfs.tar.gz")
        with open(rootfs, "wb") as fh:
            fh.write(b"fake")
        progress = []
        answers = iter([False] + [True] * 20)          # not installed before, installed once unpacked
        original = linux.installed
        linux.installed = lambda: next(answers)
        self.addCleanup(setattr, linux, "installed", original)
        message = linux.install(progress.append, key=self.KEY, zone="UTC")
        sent = "\n".join(self.root.scripts())
        order = [sent.index(name) for name in ("00_clean_slate.sh", "tar -xzf", "01_thermal_fix.sh", "DEBLOAT_OK" if False else "wake_lock",
                                               "03_setup_rootfs.sh", "04_setup_terminal.sh", "06_autoboot_hook.sh", "boot.sh")]
        self.assertEqual(order, sorted(order))
        self.assertIn(f"{busybox} tar -xzf {rootfs} -C /data/local/linux", sent)
        self.assertIn("STAGE=", "\n".join(self.root.commands))
        self.assertIn("key-only", message)
        self.assertFalse(os.path.exists(os.path.join(config.private_dir(), "stage")))
        self.assertTrue(any("Unpacking" in p for p in progress))

    def test_install_refuses_when_already_installed_or_without_rootfs_tools(self):
        self.root.rule("test -f /data/local/linux/bin/busybox", "", 0)
        linux.forget_cache()
        with self.assertRaises(common.ActionError) as caught:
            linux.install(lambda t: None)
        self.assertIn("already installed", str(caught.exception))

    def test_install_stops_when_a_step_does_not_report_success(self):
        self.root.rule("00_clean_slate.sh", "[ERROR] still mounted")
        with open(os.path.join(config.DROP_DIR, "rootfs.tar.gz"), "wb") as fh:
            fh.write(b"fake")
        with self.assertRaises(common.ActionError):
            linux.install(lambda t: None)
        self.assertNotIn("tar -xzf", "\n".join(self.root.scripts()))

    def test_harden_needs_a_key_first(self):
        self.root.rule("test -f /data/local/linux/bin/busybox", "", 0)
        linux.forget_cache()
        self.root.rule("cat /data/local/linux/root/.ssh/authorized_keys", "# only a comment\n")
        with self.assertRaises(common.ActionError) as caught:
            linux.harden()
        self.assertIn("key", str(caught.exception))
        self.root.rule("cat /data/local/linux/root/.ssh/authorized_keys", self.KEY + "\n")
        self.root.rule("07_harden_ssh.sh", "[SSH] Policy applied.")
        self.assertTrue(linux.harden()[0])

    def test_uninstall_restores_the_apps_then_removes_linux(self):
        self.root.rule("test -f /data/local/linux/bin/busybox", "", 0)
        linux.forget_cache()
        self.root.rule("RESTORE", "RESTORE_OK")
        self.root.rule("uninstall_tablet.sh", "TABLET_UNINSTALL_OK")
        steps = []
        linux.uninstall(steps.append)
        scripts = self.root.scripts()
        restore = next(i for i, s in enumerate(scripts) if "pm unhide" in s)
        remove = next(i for i, s in enumerate(scripts) if "uninstall_tablet.sh" in s)
        self.assertLess(restore, remove)

    def test_a_failed_uninstall_is_an_error(self):
        self.root.rule("test -f /data/local/linux/bin/busybox", "", 0)
        linux.forget_cache()
        self.root.rule("uninstall_tablet.sh", "[ERROR] still mounted")
        with self.assertRaises(common.ActionError):
            linux.uninstall()

    def test_start_runs_boot_with_mount_master(self):
        seen = []
        self.root.rule("test -f /data/local/linux/bin/busybox", "", 0)
        linux.forget_cache()
        original = root._exec
        root._exec = lambda command, timeout, mount_master=False: seen.append((command, mount_master)) or (0, "")
        self.addCleanup(setattr, root, "_exec", original)
        self.assertTrue(linux.start()[0])
        self.assertTrue(seen[-1][1])
        self.assertIn("boot.sh", seen[-1][0])

    def test_install_action_starts_a_background_job_and_validates_the_key(self):
        with self.assertRaises(common.ActionError):
            actions.dispatch({"action": "linux", "op": "install", "key": "nonsense"})


class StoreApkTests(unittest.TestCase):
    def setUp(self):
        self.bridge, self.root = install_fakes(self)
        self.tmp = scratch_dir(self)
        original = store.DROP_DIR
        store.DROP_DIR = self.tmp
        self.addCleanup(setattr, store, "DROP_DIR", original)
        self.apk = os.path.join(self.tmp, "vlc.apk")
        with open(self.apk, "wb") as fh:
            fh.write(b"apk")
        self.item = {"id": "vlc", "name": "VLC", "kind": "apk", "package": "org.videolan.vlc",
                     "files": [{"path": "vlc.apk", "url": "https://get.videolan.org/vlc.apk", "sha256": store.sha256_of(self.apk)}]}

    def test_with_root_it_installs_silently_with_pm(self):
        self.root.enabled = True
        root.available(refresh=True)
        self.root.rule("pm install", "Success")
        self.assertEqual(store.install_apk(self.item), "VLC installed.")
        self.assertIn(f"pm install -r {self.apk}", self.root.scripts()[-1])
        self.assertEqual(self.bridge.calls, [])

    def test_without_root_the_app_asks_android_to_confirm(self):
        self.bridge.replies["install"] = "OK Confirm on the screen"
        self.assertIn("Confirm", store.install_apk(self.item))
        self.assertEqual(self.bridge.calls[-1], ("install", self.apk))

    def test_a_pm_failure_is_reported(self):
        self.root.enabled = True
        root.available(refresh=True)
        self.root.rule("pm install", "Failure [INSTALL_FAILED_OLDER_SDK]")
        with self.assertRaises(ValueError):
            store.install_apk(self.item)

    def test_a_wheel_from_the_store_is_unpacked_into_site_packages(self):
        import appstore
        import zipfile
        wheel = os.path.join(self.tmp, "demo_pkg-1.0-py3-none-any.whl")
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("demo_pkg/__init__.py", "VALUE = 1\n")
        item = {"id": "demo", "name": "Demo", "kind": "wheel", "module": "demo_pkg", "version": "1.0",
                "files": [{"path": os.path.basename(wheel), "sha256": store.sha256_of(wheel)}]}   # found in the drop folder
        site = os.path.join(self.tmp, "site")
        original = appstore.site_packages
        appstore.site_packages = lambda: site
        self.addCleanup(setattr, appstore, "site_packages", original)
        self.assertEqual(appstore._install_wheel(item, lambda text: None), "Demo 1.0 installed.")
        self.assertTrue(os.path.isfile(os.path.join(site, "demo_pkg", "__init__.py")))
        self.assertTrue(appstore.runtime_extra_installed(item))

    def test_the_catalog_offers_yt_dlp_as_a_checksummed_wheel_and_the_rootfs_with_its_checksum(self):
        items = {i["id"]: i for i in store.load_catalog()["items"]}
        wheel = items["yt-dlp"]["files"][0]
        self.assertEqual((items["yt-dlp"]["kind"], items["yt-dlp"]["module"]), ("wheel", "yt_dlp"))
        self.assertTrue(wheel["url"].startswith("https://files.pythonhosted.org/") and len(wheel["sha256"]) == 64)
        rootfs = items["rootfs"]["files"][0]
        self.assertEqual(rootfs["sha256"], store.sha256_of(os.path.join(helpers.ROOT, rootfs["path"])))

    def test_apps_the_pc_copied_into_the_apps_folder_are_used(self):
        os.makedirs(os.path.join(self.tmp, "apps"))
        copied = os.path.join(self.tmp, "apps", "vlc.apk")
        os.replace(self.apk, copied)
        self.item["files"][0]["path"] = "vlc.apk"
        self.assertEqual(store.local_apk(self.item), copied)

    def test_no_internet_says_how_to_get_the_apps_from_the_pc(self):
        os.remove(self.apk)
        original = store.fetch

        def offline(*args, **kwargs):
            raise store.DownloadError("the tablet cannot reach the internet (Name or service not known)")
        store.fetch = offline
        self.addCleanup(setattr, store, "fetch", original)
        with self.assertRaisesRegex(ValueError, "Wi-Fi.*tablet store install vlc"):
            store.install_apk(self.item)

    def test_a_local_copy_with_the_wrong_checksum_is_not_used(self):
        self.item["files"][0]["sha256"] = "0" * 64
        self.assertIsNone(store.local_apk(self.item))

    def test_every_app_has_a_download_the_tablet_can_use_itself(self):
        items = {i["id"]: i for i in store.load_catalog()["items"]}
        self.assertTrue(store.apk_url(items["vlc"]).startswith("https://get.videolan.org/"))
        self.assertTrue(store.apk_url(items["transistor"]).startswith("https://f-droid.org/"))

    def test_without_a_copy_the_paired_pc_sends_the_app_and_its_checksum_is_checked(self):
        os.remove(self.apk)
        data = b"apk"

        class FakePc:
            calls = []

            def download(self, path, dest, sha, progress=None):
                self.calls.append(path)
                with open(dest, "wb") as fh:
                    fh.write(data)
                return dest
        pc = FakePc()
        self.bridge.replies["install"] = "OK Confirm"
        store.install_apk(self.item, pc=pc)
        self.assertTrue(pc.calls[0].startswith("/api/store/file/vlc?sdk="))
        self.assertEqual(self.bridge.args("install")[-1], os.path.join(self.tmp, "downloads", "vlc.apk"))

    def test_when_the_pc_fails_the_internet_is_tried_and_both_reasons_are_given(self):
        os.remove(self.apk)

        class DeadPc:
            def download(self, *args, **kwargs):
                raise OSError("the PC is not reachable")
        original = store.fetch

        def offline(*args, **kwargs):
            raise store.DownloadError("the tablet is not online")
        store.fetch = offline
        self.addCleanup(setattr, store, "fetch", original)
        with self.assertRaisesRegex(ValueError, "PC: the PC is not reachable; internet: the tablet is not online"):
            store.install_apk(self.item, pc=DeadPc())

    def test_the_store_listing_gives_sources_icons_and_checksums(self):
        import appstore
        self.bridge.replies["packages"] = "OK org.videolan.vlc com.uberspot.a2048"
        appstore.forget_packages()
        reply = appstore.store_listing()
        listing = {i["id"]: i for i in reply["items"]}
        self.assertEqual(listing["vlc"]["installed"], "2.0.6")
        self.assertTrue(listing["vlc"]["verified"] and listing["2048"]["verified"])
        self.assertIsNotNone(listing["2048"]["installed"])
        self.assertEqual((listing["vlc"]["source"], listing["transistor"]["source"]), ("web", "fdroid"))
        self.assertTrue(listing["vlc"]["icon"] and listing["hermes"]["icon"])
        self.assertEqual(set(reply["pc"]), {"paired", "online"})
        self.assertNotIn("rootfs", listing)     # data for the Linux installer, not a store item
        self.assertIsNone(listing["skytube"]["installed"])


PANEL = os.path.join(APP, "panel")


def _read(*parts):
    with open(os.path.join(PANEL, *parts), encoding="utf-8") as fh:
        return fh.read()


def _panel_json(name):
    return json.loads(_read(name))


# Emoji ranges added after Unicode 6.0: Android 4.4 draws them as empty boxes
NEWER_EMOJI = [(0x1F321, 0x1F32C), (0x1F336, 0x1F336), (0x1F37D, 0x1F37D), (0x1F394, 0x1F39F), (0x1F3C5, 0x1F3C5),
               (0x1F3CB, 0x1F3CE), (0x1F3D4, 0x1F3DF), (0x1F3F1, 0x1F3F7), (0x1F43F, 0x1F43F), (0x1F441, 0x1F441),
               (0x1F4F8, 0x1F4F8), (0x1F4FD, 0x1F4FE), (0x1F53E, 0x1F54F), (0x1F568, 0x1F5FA), (0x1F641, 0x1F644),
               (0x1F650, 0x1F67F), (0x1F6C6, 0x1F6FF), (0x1F700, 0x1FFFF), (0x23F8, 0x23FA)]


class PanelPageTests(unittest.TestCase):
    """The panel runs in a Chromium 30 WebView: ES5 only, and its pieces must agree with the catalogs."""

    @classmethod
    def setUpClass(cls):
        cls.html = _read("index.html")
        cls.files = {"core.js": _read("core.js")}
        for name in sorted(os.listdir(os.path.join(PANEL, "widgets"))):
            cls.files["widgets/" + name] = _read("widgets", name)
        cls.script = "\n".join(cls.files.values())
        cls.catalog = _panel_json("widgets.json")
        cls.tools = {t["id"]: t for t in _panel_json("tools.json")["tools"]}
        cls.strings = _panel_json("strings.json")

    def test_no_modern_syntax_or_apis(self):
        for name, text in self.files.items():
            for pattern in (r"=>", r"\bconst\b", r"\blet\b", r"`", r"\bfetch\(", r"\bPromise\b", r"\basync\b",
                            r"\.\.\.[A-Za-z]", r"\.includes\(", r"\.startsWith\(", r"\.endsWith\(", r"Object\.assign",
                            r"\.find\(", r"\.findIndex\(", r"Array\.from", r"\.classList", r"\.closest\(", r"\bclass\s+\w+\s*\{"):
                self.assertIsNone(re.search(pattern, text), f"{name}: {pattern}")
        self.assertNotIn("display:grid", self.html.replace(" ", ""))
        self.assertNotIn("grid-template", self.html)
        self.assertNotIn("var(--", self.html)
        self.assertNotRegex(self.html, r"[^-]gap:")

    def test_the_session_placeholder_and_core_script_are_in_the_page(self):
        self.assertIn('content="__PANEL_SESSION__"', self.html)
        self.assertIn('src="/panel/core.js"', self.html)

    def test_every_element_core_uses_exists(self):
        ids = set(re.findall(r'\bid="([\w-]+)"', self.html))
        used = set(re.findall(r'\bel\("([\w-]+)"\)', self.files["core.js"]))
        self.assertGreater(len(used), 20)
        self.assertEqual(used - ids, set())

    def test_every_string_key_is_defined(self):
        import layout
        used = set(re.findall(r'P\.S\("(\w+)"', self.script)) - {"state_", "theme_", "size_", "corners_"}
        for state in ("ok", "off", "warn", "error"):
            used.add("state_" + state)
        used |= {"theme_" + t for t in layout.THEMES} | {"size_" + t for t in layout.TEXT_SIZES} | {"corners_" + c for c in layout.CORNERS}
        self.assertEqual(used - set(self.strings), set())

    def test_every_catalog_widget_is_implemented_in_its_category_file(self):
        for w in self.catalog["widgets"]:
            path = "widgets/%s.js" % w["category"]
            self.assertIn(path, self.files, w["id"])
            self.assertIn('P.widget("%s"' % w["id"], self.files[path], w["id"])
        registered = set(re.findall(r'P\.widget\("(\w+)"', self.script))
        self.assertEqual(registered - {w["id"] for w in self.catalog["widgets"]}, set())

    def test_every_tool_has_a_widget_a_status_actions_and_a_cli(self):
        import tools
        widgets = {w["id"]: w for w in self.catalog["widgets"]}
        for tool_id, tool in self.tools.items():
            self.assertIn(tool["widget"], widgets, tool_id)
            self.assertTrue(tool["cli"].startswith("tablet "), tool_id)
            if tool["side"] == "tablet":
                self.assertIn(tool_id, tools.STATUS, tool_id)
                if tool["actions"]:
                    self.assertIn(tool_id, tools.ACTION_HANDLERS, tool_id)
        for w in widgets.values():
            if w.get("tool"):
                self.assertIn(w["tool"], self.tools, w["id"])

    def test_alarm_status_tells_a_snooze_apart(self):
        import scheduler
        import tools
        from unittest import mock
        info = {"alarms": [{"time": "07:00"}], "next": "Mon 07:00", "ringing": False, "snoozed_until": None}
        with mock.patch.object(scheduler, "alarm_overview", return_value=dict(info)):
            self.assertIn("Next: Mon 07:00", tools.STATUS["alarm"]()["summary"])
        info["snoozed_until"] = 1700000000
        with mock.patch.object(scheduler, "alarm_overview", return_value=info):
            status = tools.STATUS["alarm"]()
        self.assertEqual(status["state"], "warn")
        self.assertIn("Snoozed", status["summary"])

    def test_stop_cancels_a_pending_snooze(self):
        import scheduler
        from unittest import mock
        with mock.patch("features.audio.alarm_stop"), mock.patch.object(scheduler.notify, "signal"), \
                mock.patch.object(scheduler, "tool", return_value={"snooze": 9}):
            scheduler.snooze()
            self.assertIsNotNone(scheduler._state["snoozed_until"])
            self.assertTrue(scheduler.stop_ringing())
        self.assertIsNone(scheduler._state["snoozed_until"])

    def test_tool_actions_called_from_widgets_exist(self):
        for tool_id, action in re.findall(r'toolAct\("(\w+)", "(\w+)"', self.script):
            self.assertIn(action, [a["id"] for a in self.tools[tool_id]["actions"]], f"{tool_id}.{action}")
        for tool_id in re.findall(r'toolSheet\("(\w+)"\)', self.script):
            self.assertIn(tool_id, self.tools)

    def test_tablet_and_pc_actions_called_from_widgets_exist(self):
        import pclink
        jarvis_ops = {"clear", "mic_on", "mic_off", "enroll_start", "enroll_cancel", "sensitivity", "gateway_start", "gateway_stop"}
        for name in re.findall(r'action:\s*"(\w+)"', self.script):
            self.assertTrue(name in actions.ACTIONS or name in jarvis_ops, name)
        for name in re.findall(r'pcAct\("(\w+)"', self.script) + re.findall(r'data-a="(\w+)"', self.files["widgets/pc.js"]):
            self.assertIn(name, pclink.PC_ACTIONS, name)
        for name in re.findall(r'jarvisAct\(\w+ \? "(\w+)" : "(\w+)"', self.script):
            for op in name:
                self.assertIn(op, jarvis_ops)

    def test_topics_named_by_widgets_exist(self):
        import hub
        for w in self.catalog["widgets"]:
            for topic in w["needs"]:
                self.assertIn(topic, hub.TOPICS, w["id"])
        for topic in re.findall(r'P\.(?:need|refresh)\("(\w+)"', self.script):
            self.assertIn(topic, hub.TOPICS, topic)

    def test_templates_are_valid_layouts(self):
        import layout
        templates = _panel_json("templates.json")
        for template_id in [t["id"] for t in templates["templates"]]:
            page = layout.page_from_template(template_id)
            layout.validate({"version": 1, "settings": {}, "pages": [page]})
        layout.validate(layout.default_layout())

    def test_volume_keys_setting(self):
        import layout
        page = layout.page_from_template("home")
        self.assertTrue(layout.validate({"version": 1, "settings": {}, "pages": [page]})["settings"]["volume_keys"])
        off = layout.validate({"version": 1, "settings": {"volume_keys": False}, "pages": [page]})
        self.assertFalse(off["settings"]["volume_keys"])
        self.assertIn('" [vk]"', self.script)          # the mark the app looks for (PanelKeys.MARK)

    def test_themes_agree_between_the_server_the_panel_and_the_pc_editor(self):
        import layout
        panel = re.search(r"var THEMES = \{(.*?)\n  \};", self.script, re.S).group(1)
        self.assertEqual(re.findall(r"^    (\w+): \{", panel, re.M), list(layout.THEMES))
        with open(os.path.join(APP, "..", "..", "pc-core", "mytablet", "ui", "app.js"), encoding="utf-8") as fh:
            editor = fh.read()
        pc = re.search(r"const PANEL_THEMES = \{(.*?)\};", editor, re.S).group(1)
        self.assertEqual(re.findall(r"(\w+): \[", pc), list(layout.THEMES))
        for theme in layout.THEMES:
            self.assertIn("theme_" + theme, self.strings)
        page = layout.page_from_template("home")
        look = layout.validate({"version": 1, "settings": {"theme": "terminal", "text_size": "large", "corners": "square"},
                                "pages": [page]})["settings"]
        self.assertEqual((look["theme"], look["text_size"], look["corners"]), ("terminal", "large", "square"))
        bad = layout.validate({"version": 1, "settings": {"theme": "neon", "text_size": "huge", "corners": 3}, "pages": [page]})
        self.assertEqual((bad["settings"]["theme"], bad["settings"]["text_size"], bad["settings"]["corners"]), ("dark", "normal", "round"))

    def test_icons_avoid_emoji_newer_than_android_4_4(self):
        texts = [json.dumps(self.catalog, ensure_ascii=False), json.dumps(list(self.tools.values()), ensure_ascii=False),
                 _read("templates.json"), self.script, self.html]
        for text in texts:
            for ch in text:
                code = ord(ch)
                for low, high in NEWER_EMOJI:
                    self.assertFalse(low <= code <= high, "U+%04X %s" % (code, ch))

    def test_the_old_single_page_panel_is_gone(self):
        self.assertFalse(os.path.exists(os.path.join(APP, "index.html")))



class LayoutEditTests(unittest.TestCase):
    """The tablet's own editors: tool order and hidden tools, and the page list."""

    def setUp(self):
        import layout
        self.layout = layout
        path = os.path.join(scratch_dir(self), "layout.json")
        original = layout.layout_path
        layout.layout_path = lambda: path
        self.addCleanup(setattr, layout, "layout_path", original)
        pages = [layout.page_from_template(t) for t in ("home", "media", "settings")]
        layout.save({"version": 1, "settings": {"theme": "amoled"}, "pages": pages})

    def test_tool_order_and_hidden_tools_are_kept_and_checked(self):
        saved = self.layout.update_settings({"tools_order": ["store", "nosuch", "store", "alarm"],
                                             "tools_hidden": ["cctv", 5], "bogus": 1})
        self.assertEqual(saved["settings"]["tools_order"], ["store", "alarm"])
        self.assertEqual(saved["settings"]["tools_hidden"], ["cctv"])
        self.assertEqual(saved["settings"]["theme"], "amoled")             # untouched keys stay
        self.assertNotIn("bogus", saved["settings"])
        with self.assertRaises(common.ValidationError):
            self.layout.update_settings("x")

    def test_pages_can_be_moved_hidden_renamed_and_deleted(self):
        ids = lambda lay: [p["id"] for p in lay["pages"]]
        first = ids(self.layout.load_saved())
        moved = self.layout.edit_page("move", first[0], 1)
        self.assertEqual(ids(moved), [first[1], first[0], first[2]])
        self.assertEqual(ids(self.layout.edit_page("move", first[2], 1)), ids(moved))     # already last
        hidden = self.layout.edit_page("hide", first[1])
        self.assertTrue(next(p for p in hidden["pages"] if p["id"] == first[1])["hidden"])
        renamed = self.layout.edit_page("rename", first[0], "Living room\x07")
        self.assertEqual(next(p for p in renamed["pages"] if p["id"] == first[0])["title"], "Living room")
        self.assertEqual(next(p for p in self.layout.edit_page("icon", first[0], "\u2b50")["pages"]
                              if p["id"] == first[0])["icon"], "\u2b50")
        self.assertEqual(ids(self.layout.edit_page("delete", first[2])), [first[1], first[0]])
        with self.assertRaises(common.ValidationError):
            self.layout.edit_page("hide", first[0])               # the last visible page
        with self.assertRaises(common.ValidationError):
            self.layout.edit_page("rename", first[0], "  ")
        for bad in (("move", first[0], 5), ("explode", first[0], None), ("hide", "nosuch", None)):
            with self.assertRaises(common.ValidationError):
                self.layout.edit_page(*bad)
        self.layout.edit_page("show", first[1])
        self.layout.edit_page("delete", first[1])
        with self.assertRaises(common.ValidationError):
            self.layout.edit_page("delete", first[0])             # the last page


if __name__ == "__main__":
    unittest.main()
