#!/usr/bin/env python3
"""
gif-player: toca um GIF como ASCII colorido no terminal, com música e letra (.lrc).

Uso:
    python gif-player.py animacao.gif musica.mp3 letra.lrc
    (ou arraste os arquivos para cima do .exe; a ordem não importa)

Windows: o áudio usa o MCI do próprio sistema (MP3/WAV/WMA), sem instalar nada.
Linux/macOS: usa pygame-ce (pip install pygame-ce).
"""
import sys, os, re, time, shutil, argparse, bisect, ctypes, random, traceback


# ---------------------------------------------------------------- console
def setup_console():
    """UTF-8 na saída + códigos ANSI ativos no console do Windows."""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            h = k32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_uint()
            if k32.GetConsoleMode(h, ctypes.byref(mode)):
                k32.SetConsoleMode(h, mode.value | 0x0004)  # VIRTUAL_TERMINAL_PROCESSING
        except Exception:
            pass


setup_console()

from PIL import Image, ImageSequence, ImageOps  # noqa: E402

HIDE, SHOW = "\033[?25l", "\033[?25h"
HOME, CLEAR, RESET = "\033[H", "\033[2J", "\033[0m"

RAMP = r""" .'`^",:;Il!i><~+_-?][}{1)(|\/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$"""
N = len(RAMP)
CHAR_ASPECT = 0.5  # célula do terminal é ~2x mais alta que larga

try:
    LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # Pillow antigo
    LANCZOS = Image.LANCZOS


# ---------------------------------------------------------------- áudio
class WinAudio:
    """Toca MP3/WAV/WMA via MCI (winmm.dll). Sem dependências."""

    def __init__(self, path):
        self.w = ctypes.windll.winmm
        self._mci("close song")
        err, _ = self._mci('open "%s" type mpegvideo alias song' % os.path.abspath(path))
        if err:
            buf = ctypes.create_unicode_buffer(256)
            self.w.mciGetErrorStringW(err, buf, 255)
            raise RuntimeError("Não consegui abrir o áudio (%s). Use MP3, WAV ou WMA." % buf.value)
        self._mci("set song time format milliseconds")

    def _mci(self, cmd):
        buf = ctypes.create_unicode_buffer(256)
        err = self.w.mciSendStringW(cmd, buf, 255, 0)
        return err, buf.value

    def play(self):
        self._mci("play song")

    def position(self):
        _, v = self._mci("status song position")
        return int(v) / 1000 if v.isdigit() else 0.0

    def playing(self):
        _, m = self._mci("status song mode")
        return m == "playing"

    def stop(self):
        self._mci("stop song")
        self._mci("close song")


class PygameAudio:
    """Para Linux/macOS."""

    def __init__(self, path):
        os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
        try:
            import pygame
        except ImportError:
            raise RuntimeError("Instale o pygame-ce:  pip install pygame-ce")
        self.pg = pygame
        pygame.mixer.init()
        pygame.mixer.music.load(path)
        self.t0 = 0.0

    def play(self):
        self.pg.mixer.music.play()
        self.t0 = time.perf_counter()

    def position(self):
        return time.perf_counter() - self.t0

    def playing(self):
        return self.pg.mixer.music.get_busy()

    def stop(self):
        self.pg.mixer.music.stop()


def make_audio(path):
    return WinAudio(path) if os.name == "nt" else PygameAudio(path)


# ---------------------------------------------------------------- letra
def parse_lrc(path):
    items, offset = [], 0.0
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            mo = re.match(r"\s*\[offset:\s*([+-]?\d+)\s*\]", line, re.I)
            if mo:
                offset = int(mo.group(1)) / 1000  # positivo = letra aparece mais cedo
                continue
            tags = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", line)
            text = re.sub(r"\[[^\]]*\]", "", line).strip()
            for m, s in tags:
                items.append((int(m) * 60 + float(s) - offset, text))
    items.sort(key=lambda x: x[0])
    return [t for t, _ in items], [x for _, x in items]


def center(text, width):
    text = text[:width]
    return text.center(width)


# ---------------------------------------------------------------- animação
def render(img, quant, jitter):
    w, h = img.size
    px = img.load()
    rnd = random.Random()
    lines = []
    for y in range(h):
        out, prev = [], None
        for x in range(w):
            r, g, b = px[x, y]
            lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255
            i = int(lum * (N - 1))
            if jitter:
                i = min(N - 1, max(0, i + rnd.randint(-jitter, jitter)))
            ch = RAMP[i]

            # cor vívida mesmo em caracteres "leves"
            m = max(r, g, b)
            if m > 0:
                k = 255 / m
                r, g, b = int(r * k), int(g * k), int(b * k)
            if quant:
                r, g, b = r & ~quant, g & ~quant, b & ~quant

            if (r, g, b) != prev:
                out.append("\033[38;2;%d;%d;%dm" % (r, g, b))
                prev = (r, g, b)
            out.append(ch)
        lines.append("".join(out) + RESET)
    return lines


def load_frames(path, cols, rows, quant, jitter, contrast):
    gif = Image.open(path)
    w, h = gif.size
    scale = min(cols / w, rows / (h * CHAR_ASPECT))
    tw = max(1, int(w * scale))
    th = max(1, int(h * scale * CHAR_ASPECT))
    pad = " " * ((cols - tw) // 2)

    total_frames = getattr(gif, "n_frames", 1)
    frames, delays = [], []
    for n, frame in enumerate(ImageSequence.Iterator(gif), 1):
        d = frame.info.get("duration", 100) / 1000
        delays.append(d if d >= 0.02 else 0.1)

        rgba = frame.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        bg.alpha_composite(rgba)
        img = bg.convert("RGB").resize((tw, th), LANCZOS)
        if contrast:
            img = ImageOps.autocontrast(img, cutoff=1)

        frames.append("\n".join(pad + l for l in render(img, quant, jitter)))
        print("Renderizando frames... %d/%d" % (n, total_frames), end="\r", flush=True)

    ends, total = [], 0.0
    for d in delays:
        total += d
        ends.append(total)
    return frames, ends, total


# ---------------------------------------------------------------- arquivos
def clean(p):
    return p.strip().strip('"').strip("'")


def resolve_files(paths):
    gif = audio = lrc = None
    for a in paths:
        ext = os.path.splitext(a)[1].lower()
        if ext == ".gif":
            gif = a
        elif ext in (".mp3", ".wav", ".wma", ".ogg", ".flac", ".m4a"):
            audio = a
        elif ext == ".lrc":
            lrc = a

    interactive = not paths
    if not gif:
        gif = clean(input("Caminho do GIF: "))
    if not audio:
        audio = clean(input("Caminho da música (.mp3/.wav): "))
    if interactive and not lrc:
        v = clean(input("Caminho da letra .lrc (Enter para pular): "))
        lrc = v or None

    for label, p in (("GIF", gif), ("Música", audio)):
        if not p or not os.path.isfile(p):
            raise SystemExit("%s não encontrado: %s" % (label, p))
    if lrc and not os.path.isfile(lrc):
        print("Aviso: letra não encontrada, seguindo sem letra.")
        lrc = None
    return gif, audio, lrc


# ---------------------------------------------------------------- main
def run(args):
    gif, audio_path, lrc = resolve_files(args.files)

    if not args.no_wait:
        input("Maximize a janela (ou ajuste a fonte) e pressione Enter para começar... ")

    cols, rows = shutil.get_terminal_size()
    cols -= 1  # evita quebra de linha automática no último caractere
    lyric_rows = args.lyric_rows if lrc else 0
    anim_rows = max(4, rows - lyric_rows - 1)

    frames, ends, total = load_frames(gif, cols, anim_rows, args.quant,
                                      args.jitter, not args.no_contrast)
    times, lyrics = parse_lrc(lrc) if lrc else ([], [])

    audio = make_audio(audio_path)

    print(CLEAR + HIDE, end="")
    audio.play()
    last_frame, last_line = -1, -2

    try:
        while audio.playing():
            t = audio.position()

            fi = min(bisect.bisect_left(ends, t % total), len(frames) - 1)
            li = bisect.bisect_right(times, t - args.offset) - 1 if times else -1

            if fi != last_frame or li != last_line:
                buf = [HOME, frames[fi]]
                if lyric_rows:
                    buf.append("\n" + "─" * cols)
                    for off in range(-1, lyric_rows - 2):
                        j = li + off
                        txt = lyrics[j] if 0 <= j < len(lyrics) else ""
                        style = "\033[1;97m" if off == 0 else "\033[2m"
                        buf.append("\n" + style + center(txt, cols) + RESET)
                sys.stdout.write("".join(buf))
                sys.stdout.flush()
                last_frame, last_line = fi, li

            time.sleep(0.01)
    finally:
        audio.stop()
        print(SHOW + RESET + CLEAR + HOME, end="")


def parse_args():
    ap = argparse.ArgumentParser(description="GIF em ASCII colorido com música e letra.")
    ap.add_argument("files", nargs="*", help=".gif, áudio e .lrc (qualquer ordem)")
    ap.add_argument("--lyric-rows", type=int, default=5, help="linhas reservadas para a letra")
    ap.add_argument("--offset", type=float, default=0.0,
                    help="segundos para atrasar a letra (negativo adianta)")
    ap.add_argument("--quant", type=int, default=0,
                    help="arredonda cores (ex: 7): frames mais leves em terminais grandes")
    ap.add_argument("--jitter", type=int, default=0,
                    help="sorteia caracteres vizinhos na rampa (ex: 2)")
    ap.add_argument("--no-contrast", action="store_true", help="desliga o autocontraste")
    ap.add_argument("--no-wait", action="store_true", help="não pede Enter antes de começar")
    return ap.parse_args()


def main():
    try:
        run(parse_args())
    except KeyboardInterrupt:
        pass
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code)
            input("\nPressione Enter para sair...")
            sys.exit(1)
    except Exception:
        print(SHOW + RESET)
        traceback.print_exc()
        input("\nOcorreu um erro. Pressione Enter para sair...")
        sys.exit(1)


if __name__ == "__main__":
    main()
