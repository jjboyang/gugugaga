"""Desktop Pet — main entry point."""
import os
import sys
import signal
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from pet.diagnostics import diagnostics
from pet.window import PetWindow
from pet.animation import AnimationEngine
from pet.motion.penguin import PenguinAnimator
from pet.resources import DAFEIYU_DIR
from pet.explore.exploration_controller import ExplorationController
from pet.ipc import PetIPC
from pet.life.controller import LifeController
from pet.music.music_history import MusicMemory
from pet.motion.expressions import scene
from pet.motion.rig_animator import RigAnimator
from pet.focus.pomodoro_controller import PomodoroController
from pet.work.work_mode import WorkMode


DEBUG = os.environ.get("PET_DEBUG") == "1"


def _dlog(*args):
    if DEBUG:
        print("[pet]", *args, file=sys.stderr, flush=True)


def main():
    diagnostics.start()
    _dlog("starting; platform=", sys.platform, "python=", sys.version.split()[0])
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    _dlog("QApplication ready")

    window = PetWindow(debug=DEBUG)
    # Disable the legacy sleep -> screen-centre walk. Local idle strolls are
    # scheduled independently and stay within 80px of their starting position.
    os.environ["DESKTOP_PET_SLEEP_WADDLE_MS"] = "0"
    fish_sprites = str(DAFEIYU_DIR)
    engine = AnimationEngine(sprites_dir=fish_sprites)
    original_idle_sleep_ms = engine.idle_sleep_ms
    fish_idle_sleep_ms = original_idle_sleep_ms if "DESKTOP_PET_IDLE_SLEEP_MS" in os.environ else 120000
    selected_character = ["dafeiyu"]
    engine.angry_hold_ms = 3500
    engine.set_idle_sleep_ms(fish_idle_sleep_ms)

    rig = RigAnimator(
        engine, window,
        DAFEIYU_DIR / "rig",
        parent=app, use_clips=os.environ.get("DAFEIYU_RENDERER") != "rig",
    )
    rig.frame_changed.connect(window.set_pixmap)
    window._rig_handles_sway = True

    penguin = PenguinAnimator(rig)

    def switch_character():
        rig.set_enabled(False)
        penguin.stop()
        fish = selected_character[0] == "penguin"
        selected_character[0] = "dafeiyu" if fish else "penguin"
        window.set_character(selected_character[0])
        diagnostics.record("app.character", character=selected_character[0])
        engine.angry_hold_ms = 3500 if fish else 450
        engine.set_idle_sleep_ms(fish_idle_sleep_ms if fish else original_idle_sleep_ms)
        engine.frame_index = 0
        if fish:
            engine._load_all_sprites()
            rig.set_enabled(True)
        else:
            penguin.enable()

    window.character_switch_requested.connect(switch_character)

    pomodoro = PomodoroController(window, rig)
    # Keep the controller reachable for the whole window lifetime.
    window.pomodoro = pomodoro
    app.aboutToQuit.connect(pomodoro.shutdown)
    work = WorkMode(window, rig)
    music = MusicMemory(window)
    music.listening.connect(lambda: scene(rig, 'listen'))
    exploration = ExplorationController(
        window, rig, is_active=lambda: selected_character[0] == "dafeiyu", music_topics=music.exploration_topics,
    )
    window.life = LifeController(window, exploration, music,
                                 lambda: work.active or pomodoro.model.phase != "idle")
    app.aboutToQuit.connect(window.life.shutdown)
    app.aboutToQuit.connect(exploration.shutdown)
    app.aboutToQuit.connect(music.shutdown)
    app.aboutToQuit.connect(work.stop)

    ipc = PetIPC()
    _dlog("window/engine/ipc constructed")
    _dlog("sprites loaded:", {k: len(v) for k, v in engine.frames.items()})

    app.aboutToQuit.connect(ipc.stop)
    app.aboutToQuit.connect(rig.stop)

    ipc.phase_changed.connect(lambda _phase: rig.cancel_interaction())
    ipc.phase_changed.connect(engine.set_state)
    app.aboutToQuit.connect(penguin.stop)

    window.interaction_started.connect(engine.notify_user_activity)
    window.interaction_started.connect(rig.notify_user_activity)

    window.drag_started.connect(engine.notify_user_activity)
    window.drag_started.connect(engine.begin_drag)
    window.drag_started.connect(rig.notify_drag_started)
    window.drag_ended.connect(engine.end_drag)
    window.drag_ended.connect(rig.notify_drag_ended)
    window.drag_moved.connect(rig.notify_drag_motion)
    window.come_here_requested.connect(rig.call_over)
    window.face_tapped.connect(rig.touch_face)
    window.pet_tapped.connect(engine.notify_pet_tap)
    window.pet_tapped.connect(
        lambda: rig.notify_tap() if selected_character[0] == "dafeiyu" else None
    )

    engine.waddle_started.connect(
        lambda: window.start_waddle()
        if not work.active and pomodoro.model.phase == "idle" and pomodoro.model.focus_since_activity < 7200
        else None
    )
    engine.waddle_cancelled.connect(window.stop_waddle)
    window.waddle_completed.connect(engine.on_waddle_complete)

    ipc.question_received.connect(lambda text, opts: window.show_question(text, opts))
    window.question_answered.connect(ipc.set_answer)

    def cleanup(*args):
        ipc.stop()
        app.quit()

    window.quit_requested.connect(cleanup)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    # Qt's C++ event loop blocks the Python interpreter, so POSIX signals
    # (SIGINT / SIGTERM) won't be delivered until Python regains control.
    # A no-op timer wakes the interpreter periodically so Ctrl+C works.
    _sigwake = QTimer()
    _sigwake.start(250)
    _sigwake.timeout.connect(lambda: None)

    ipc.start()
    engine.set_state("idle")
    rig.set_enabled(True)
    window.show()
    window.raise_()
    window.activateWindow()
    diagnostics.window(window)
    diagnostics.record("app.ready")

    _dlog("window.show() called")
    _dlog("  geometry        =", window.geometry())
    _dlog("  frameGeometry   =", window.frameGeometry())
    _dlog("  isVisible       =", window.isVisible())
    _dlog("  windowState     =", window.windowState())
    scr = window.screen()
    if scr is not None:
        _dlog("  screen name     =", scr.name())
        _dlog("  screen geom     =", scr.geometry())
        _dlog("  screen avail    =", scr.availableGeometry())
        _dlog("  devicePixelRatio=", scr.devicePixelRatio())

    result = app.exec()
    diagnostics.stop()
    sys.exit(result)


if __name__ == "__main__":
    main()
