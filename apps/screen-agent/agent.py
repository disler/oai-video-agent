import argparse
import asyncio
import ctypes
import io
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, closing
from pathlib import Path

from PIL import Image, ImageChops

import settings as agent_settings
from agents import MODES, load
from console import tell
from live import Live
from local_live import LocalLive
from media import FPS, RATE, SAMPLES, Feed, capture
from problem import Problem

HELPER = ".data/calculator"


def calculator(*args):
    try:
        return subprocess.check_output([HELPER, *args], text=True, timeout=5).strip()
    except FileNotFoundError:
        raise RuntimeError(
            "The macOS Calculator/window helper (.data/calculator) is not available "
            "on this platform. Use the display target."
        ) from None


def list_windows_windows():
    """List visible top-level windows on Windows: id, title."""
    if os.name != "nt":
        return calculator("windows")
    user32 = ctypes.windll.user32

    def title_of(hwnd):
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value.strip()

    rows = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            title = title_of(hwnd)
            if title:
                rows.append(f"{hwnd}\t{title}")
        return True

    user32.EnumWindows(callback, 0)
    return "\n".join(rows) if rows else "No visible top-level windows."


PROMPTS = {
    "/explain": "Explain what is on screen, what the person is doing, and what visible details support your explanation. Separate anything uncertain.",
    "/changes": "What changed since my previous question? Describe the sequence and point out anything unexpected.",
    "/next": "What is the next useful check based on this screen? Give one reason. Do not take any action.",
}
HELP = "/explain  /changes  /next  /status  /agents  /help  /quit"


def select_window(target):
    if target == "display":
        return None
    if target == "calculator":
        return calculator("window")
    if target.isascii() and target.isdecimal() and int(target) > 0:
        return calculator("select", target)
    raise ValueError("Choose display, calculator, or a window ID from the capture Mac.")


def unchanged(a, b):
    with Image.open(io.BytesIO(a)) as left, Image.open(io.BytesIO(b)) as right:
        return (
            left.size == right.size and not ImageChops.difference(left, right).getbbox()
        )


async def demo(problem):
    if os.name == "nt":
        raise RuntimeError(
            "The scripted Calculator demo uses macOS Calculator and screen helpers; "
            "it is not available on Windows. Use live/watch with the display target."
        )
    for prompt in ("open", "solve", "result"):
        if not Path(f".data/prompts/{prompt}.mp3").is_file():
            raise SystemExit(
                "Generate the three prompts with just speech prompts. "
                "For a Mini demo, also run just mini prompts."
            )
    subprocess.run(["open", "-a", "Calculator"], check=True)
    await asyncio.sleep(1)
    window = calculator("window")

    async def press(key):
        await asyncio.to_thread(calculator, key, window)
        await asyncio.sleep(0.55)

    await press("clear")
    await press("clear")

    def grab():
        return capture(window)

    await Live(grab).run(lambda session: exercise(session, problem, press, grab))


async def exercise(session, problem, press, grab):
    session.log("problem", expression=problem.expression, expected=problem.answer)
    name = await session.ask("open")
    if "calculator" not in name.lower():
        raise RuntimeError("App not identified. Stopping.")
    for key in problem.expression:
        await press(key)
        session.log("key", key=key)
    before = await asyncio.to_thread(grab)
    (session.folder / "before.jpg").write_bytes(before)
    prediction = await session.ask("solve")
    if not problem.correct(prediction):
        raise RuntimeError(f"Expected {problem.answer}. Enter withheld.")
    if not unchanged(before, await asyncio.to_thread(grab)):
        raise RuntimeError("Calculator changed during prediction. Enter withheld.")
    session.log("sending_enter")
    await press("enter")
    session.log("enter")
    after = await asyncio.to_thread(grab)
    (session.folder / "after.jpg").write_bytes(after)
    if unchanged(before, after) or not problem.correct(await session.ask("result")):
        raise RuntimeError("Result was not confirmed")
    session.log("verified")


LIVE_MINUTES = 120  # default and longest live session: two hours


def terminal_input():
    """Where typed questions are read from.

    The event loop makes the file it reads non-blocking. In a terminal, stdin
    and stdout are one open file, so reading stdin itself would make stdout
    non-blocking too, and a long print would fail with BlockingIOError. Reading
    the terminal through its own open file leaves stdout alone. Windows does not
    expose ``os.ttyname``; there ``stdin_lines`` reads on a daemon thread instead.
    """
    if os.name != "nt" and sys.stdin.isatty():
        return open(os.ttyname(sys.stdin.fileno()), "rb", buffering=0)
    return sys.stdin


async def stdin_lines():
    """Yield lines from stdin without registering a console pipe with asyncio.

    ProactorEventLoop on Windows cannot connect console handles with
    ``connect_read_pipe``. A daemon thread blocks on ``readline`` and hands lines
    to the event loop, which works for terminals, pipes and DEVNULL alike.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def reader():
        try:
            while True:
                line = sys.stdin.readline()
                if not line:
                    break
                loop.call_soon_threadsafe(queue.put_nowait, line)
        except Exception:
            pass
        finally:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except RuntimeError:
                pass

    threading.Thread(target=reader, daemon=True, name="stdin-reader").start()
    while True:
        line = await queue.get()
        if line is None:
            return
        yield line


STANDBY = 30  # quiet seconds before a live session goes to standby


def standby_seconds(value):
    seconds = int(value)
    if seconds and not 5 <= seconds <= 60:
        raise argparse.ArgumentTypeError("Use 0 for no standby, or 5 to 60 seconds.")
    return seconds


def frame_rate(value):
    rate = float(value)
    if not 0.1 <= rate <= 4:
        raise argparse.ArgumentTypeError("Use 0.1 to 4 frames a second.")
    return rate


def session_minutes(value):
    minutes = int(value)
    if not 1 <= minutes <= LIVE_MINUTES:
        raise argparse.ArgumentTypeError(f"Use 1 to {LIVE_MINUTES} minutes.")
    return minutes


async def handle_local_command(session, text, show):
    """Handle a slash command common to all local input sources.

    Returns True when the text should be sent to the model.
    """
    if text == "/status":
        show(f"Sharing | {session.screen.count} frames | {session.folder}")
        return False
    if text == "/agents":
        listed = await session.agents.call("list_agents", {})
        for agent in listed.get("agents") or ["No agents."]:
            if isinstance(agent, dict):
                show(
                    f"{agent.get('agent', '?')} — {agent.get('status', '?')}: "
                    f"{agent.get('task', '')}"
                )
            else:
                show(agent)
        return False
    if text.startswith("/") and text not in PROMPTS:
        show(HELP)
        return False
    if len(text) > 500:
        show("Keep each question under 501 characters.")
        return False
    return True


async def local_questions(session, target, voice):
    """Typed, voice and dashboard questions for a LocalLive session."""
    if voice:
        mic = session.start_microphone()
        if mic is not None:
            session.console.tell(
                "Microphone listening. Speak or type a question.", "setup"
            )
    ways = "Speak or type" if voice else "Type"
    show = session.console.tell
    show(
        f"Sharing {target} via local OmniRoute loop. {ways} a question, /help or /quit.",
        "setup",
    )
    async for line in stdin_lines():
        text = line.strip()
        if not text:
            continue
        if text == "/quit":
            return
        if text.startswith("/"):
            if not await handle_local_command(session, text, show):
                continue
        text = PROMPTS.get(text, text)
        await session.ask_local(text)
        show("Next question or /quit")
    # stdin closed (for example a dashboard-started process with DEVNULL). Keep the
    # session alive for voice and dashboard questions until stopped or timed out.
    if not session.stop_event.is_set():
        await session.stop_event.wait()


async def watch_local(target, voice, minutes, mode, standby, fps, values):
    """Run a session through the local OmniRoute loop (Windows/free-model mode)."""
    voice_enabled = bool(voice and values.get("voice", True))
    info = {
        "target": target,
        "voice": voice_enabled,
        "minutes": minutes,
    }
    feed = Feed()
    try:
        await asyncio.to_thread(feed.grab)  # a frame first, then start the session
        session = LocalLive(
            feed.grab,
            None,
            mode,
            info,
            standby,
            fps,
            settings_path=agent_settings.settings_path(),
        )
        try:
            async with asyncio.timeout(minutes * 60) as timer:
                await session.run(lambda live: local_questions(live, target, voice_enabled))
        except TimeoutError:
            if not timer.expired():
                raise
            tell(f"{minutes}-minute limit reached.")
    finally:
        feed.close()


async def watch(target, voice=False, minutes=5, mode="herdr", standby=0, fps=FPS):
    window = select_window(target)
    # Check the agent mode before the session starts.
    tell(await load(mode).check(), "setup")
    values = agent_settings.load_settings()
    if agent_settings.use_local_loop(values):
        await watch_local(target, voice, minutes, mode, standby, fps, values)
        return

    # Upstream GPT-Live WebRTC path (macOS/Linux with an OpenAI key and provider openai).
    reader = asyncio.StreamReader()
    pipe, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), terminal_input()
    )
    devices = ExitStack()
    speaker = None
    if voice:
        import sounddevice as sd

        speaker = devices.enter_context(
            sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16")
        )

    async def questions(session):
        if voice:
            # Open the microphone once the call is up so no backlog builds.
            devices.enter_context(
                sd.RawInputStream(
                    samplerate=RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=SAMPLES,
                    callback=session.voice.microphone,
                )
            )
        ways = "Speak or type" if voice else "Type"
        show = session.console.tell
        show(
            f"Sharing {target} for up to {minutes} minutes. {ways} a question, /help or /quit.",
            "setup",
        )
        turn = 0
        while line := await reader.readline():
            text = line.decode().strip()
            if text == "/quit":
                break
            if not text:
                continue
            if text == "/status":
                show(
                    f"Sharing {target} | {session.screen.count} frames | {session.folder}"
                )
                continue
            if text == "/agents":
                listed = await session.agents.call("list_agents", {})
                for agent in listed["agents"] or ["No agents."]:
                    show(agent)
                continue
            if text.startswith("/") and text not in PROMPTS:
                show(HELP)
                continue
            text = PROMPTS.get(text, text)
            if len(text) > 500:
                show("Keep each question under 501 characters.")
                continue
            turn += 1
            audio = session.folder / f"question-{turn}.aiff"
            await asyncio.to_thread(
                subprocess.run,
                ["say", "-o", str(audio), "--", text],
                check=True,
                timeout=10,
            )
            await session.ask(f"question-{turn}", audio)
            show("Next question or /quit")

    try:
        feed = Feed(window)
        devices.callback(feed.close)
        await asyncio.to_thread(feed.grab)  # a frame first, then the paid session
        async with asyncio.timeout(minutes * 60) as timer:
            info = {"target": target, "voice": voice, "minutes": minutes}
            await Live(feed.grab, speaker, mode, info, standby, fps).run(questions)
    except TimeoutError:
        if not timer.expired():
            raise
        tell(f"{minutes}-minute limit reached.")
    finally:
        devices.close()
        pipe.close()


RUNS = Path(".data/runs")  # one folder per session


def running(runs=RUNS, fresh=15):
    """Sessions that are running now. A session writes its log at least every five seconds,
    and its last event is stopped."""
    now = time.time()
    return sorted(
        log.parent.name
        for log in Path(runs).glob("*/events.jsonl")
        if now - log.stat().st_mtime < fresh
        and '"event": "stopped"' not in log.read_text().rstrip().rpartition("\n")[2]
    )


def clear_work(runs=RUNS):
    """Delete the scratch folders agents worked in. Returns the folders removed.

    Only <run>/agents/<name>/work goes. Session logs, recordings and notes stay, and so
    does any project folder an agent was pointed at.
    """
    removed = []
    for work in sorted(Path(runs).glob("*/agents/*/work")):
        if work.is_symlink():
            work.unlink()
        else:
            shutil.rmtree(work)
        removed.append(work)
        for folder in (
            work.parent,
            work.parent.parent,
        ):  # the agent's folder, then agents/
            if not any(folder.iterdir()):
                folder.rmdir()
    return removed


async def reset(force=False, runs=RUNS):
    """Free the names of voice-started agents and clear their scratch work."""
    if (live := running(runs)) and not force:
        raise RuntimeError(
            f"A session is running ({', '.join(live)}). Quit it first, or add --force "
            "to close its agents and delete their work too."
        )
    herdr = load("herdr")
    try:
        closed = await herdr.reset()
    except herdr.HerdrError as exc:
        if exc.code != "not_running":
            raise
        tell("herdr is not running, so no panes were open.", "reset")
    except (OSError, AttributeError):
        closed = None
        tell("herdr is not available on this platform, so no panes were open.", "reset")
    else:
        if closed is None:
            said = f"herdr workspace {herdr.WORKSPACE} was not open, so no names were held."
        else:
            said = (
                f"Closed herdr workspace {herdr.WORKSPACE} with {len(closed)} panes: "
                f"{', '.join(closed)}. Those names are free again."
            )
        tell(said, "reset")
    removed = clear_work(runs)
    tell(f"Deleted {len(removed)} agent work folders in {runs}.", "reset")


async def talk(seconds):
    values = agent_settings.load_settings()
    if agent_settings.use_local_loop(values):
        feed = Feed()
        try:
            await asyncio.to_thread(feed.grab)
            info = {"target": "display", "voice": True, "minutes": None}
            session = LocalLive(
                feed.grab,
                None,
                values.get("agent_mode", "pi"),
                info,
                0,
                2,
                settings_path=agent_settings.settings_path(),
            )

            async def run_talk(live):
                live.start_microphone()
                await asyncio.sleep(seconds)

            await session.run(run_talk)
        finally:
            feed.close()
        return
    import sounddevice as sd

    with (
        closing(Feed()) as feed,
        sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16") as speaker,
    ):
        await asyncio.to_thread(feed.grab)  # a frame first, then the paid session
        session = Live(feed.grab, speaker)
        with sd.RawInputStream(
            samplerate=RATE,
            channels=1,
            dtype="int16",
            blocksize=SAMPLES,
            callback=session.voice.microphone,
        ):
            await session.run(lambda _: asyncio.sleep(seconds))


def options():
    """The command line of every mode."""
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("windows")
    modes.add_parser("demo").add_argument("expression", nargs="?", default="37+58")
    typed = modes.add_parser("watch")
    typed.add_argument("target")
    live = modes.add_parser("live")
    live.add_argument("target")
    live.add_argument("minutes", type=session_minutes, nargs="?", default=LIVE_MINUTES)
    default_agents = "pi" if os.name == "nt" else "herdr"
    for sub in (typed, live):
        # herdr: agents and terminals in herdr panes. pi: private pi processes.
        sub.add_argument("--agents", choices=MODES, default=default_agents)
        # Your own command that starts pi in a herdr pane, such as the ipi function.
        sub.add_argument("--pi", metavar="COMMAND")
        # Go to standby ($0.02 a minute) after this many quiet seconds. 0 keeps it
        # active. A live session does it by default, a typed one only when asked.
        sub.add_argument(
            "--standby",
            type=standby_seconds,
            default=STANDBY if sub is live else 0,
            metavar="SECONDS",
        )
        # Screen frames sent each second. Fewer frames mean fewer context resets.
        sub.add_argument("--fps", type=frame_rate, default=FPS)
    modes.add_parser("talk").add_argument("seconds", type=int)
    # Close voice-started agents and delete their scratch work. --force does it
    # while a session is running.
    modes.add_parser("reset").add_argument("--force", action="store_true")
    return parser


if __name__ == "__main__":
    if os.name != "nt":
        os.umask(0o077)
    parser = options()
    args = parser.parse_args()
    try:
        if args.mode == "reset":
            asyncio.run(reset(args.force))
        elif args.mode == "windows":
            print(list_windows_windows())
        elif args.mode == "demo":
            asyncio.run(demo(Problem.parse(args.expression)))
        elif args.mode in ("watch", "live"):
            if args.pi:
                if args.agents != "herdr":
                    raise ValueError(
                        "--pi needs herdr mode. The command is typed in a herdr pane."
                    )
                load("herdr").PI_COMMAND = args.pi
            asyncio.run(
                watch(
                    args.target,
                    args.mode == "live",
                    getattr(args, "minutes", 5),
                    args.agents,
                    args.standby,
                    args.fps,
                )
            )
        else:
            asyncio.run(talk(args.seconds))
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    except KeyboardInterrupt:
        pass
