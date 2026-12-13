#!/usr/bin/env python3
"""
gif-player: toca um GIF como ASCII colorido no terminal, com música e letra (.lrc).

Modo "leigo": basta dar duplo clique. O programa procura sozinho o .gif, o áudio e
o .lrc, nesta ordem:
    1) arquivos passados por argumento / arrastados para cima do .exe
    2) arquivos embutidos no .exe (pasta "media" no momento do build)
    3) arquivos na pasta "media" ou na mesma pasta do programa
    4) se nada for achado, pergunta os caminhos

Durante a reprodução: Esc ou Q para sair.

Windows: áudio via MCI do próprio sistema (MP3/WAV/WMA), sem instalar nada.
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


def go_big():
    """Tenta deixar a janela grande (melhor esforço). Retorna função que desfaz."""
    nothing = lambda: None
    if os.name != "nt":
        return nothing
    try:
        user32 = ctypes.windll.user32
        if os.environ.get("WT_SESSION"):  # Windows Terminal: alterna tela cheia com F11
            if shutil.get_terminal_size()[0] >= 140:
                return nothing

            def f11():
                user32.keybd_event(0x7A, 0, 0, 0)
                user32.keybd_event(0x7A, 0, 2, 0)

            f11()
            time.sleep(0.8)
            return f11
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()  # console clássico: maximiza
        if hwnd:
            user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
            time.sleep(0.4)
            return lambda: user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    except Exception:
        pass
    return nothing


def quit_key_pressed():
    if os.name == "nt":
        import msvcrt
        while msvcrt.kbhit():
            if msvcrt.getwch() in ("q", "Q", "\x1b"):
                return True
    return False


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
    return text[:width].center(width)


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
        print("Preparando a animação... %d%%" % (n * 100 // total_frames), end="\r", flush=True)

    ends, total = [], 0.0
    for d in delays:
        total += d
        ends.append(total)
    return frames, ends, total


# ---------------------------------------------------------------- arquivos
AUDIO_EXT = (".mp3", ".wav", ".wma", ".ogg", ".flac", ".m4a")


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".gif":
        return "gif"
    if ext in AUDIO_EXT:
        return "audio"
    if ext == ".lrc":
        return "lrc"
    return None


def search_dirs():
    """Onde procurar arquivos automaticamente (embutidos primeiro)."""
    dirs = []
    mei = getattr(sys, "_MEIPASS", None)  # pasta temporária do .exe --onefile
    if mei:
        dirs += [os.path.join(mei, "media"), mei]
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    dirs += [os.path.join(base, "media"), base]
    seen, out = set(), []
    for d in dirs:
        if os.path.isdir(d) and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def auto_find():
    found = {}
    for d in search_dirs():
        for name in sorted(os.listdir(d)):
            p = os.path.join(d, name)
            k = kind_of(name)
            if k and k not in found and os.path.isfile(p):
                found[k] = p
    return found


def clean(p):
    return p.strip().strip('"').strip("'")


def resolve_files(paths):
    files = {}
    for a in paths:
        k = kind_of(a)
        if k:
            files[k] = a
    for k, v in auto_find().items():
        files.setdefault(k, v)

    if not files.get("gif") or not files.get("audio"):
        print("Não encontrei os arquivos automaticamente. Informe os caminhos")
        print("(dica: arraste o arquivo para esta janela e aperte Enter).\n")
        if not files.get("gif"):
            files["gif"] = clean(input("GIF: "))
        if not files.get("audio"):
            files["audio"] = clean(input("Música (.mp3/.wav): "))
        if not files.get("lrc"):
            v = clean(input("Letra .lrc (Enter para pular): "))
            if v:
                files["lrc"] = v

    for label, key in (("GIF", "gif"), ("Música", "audio")):
        p = files.get(key)
        if not p or not os.path.isfile(p):
            raise SystemExit("%s não encontrado: %s" % (label, p))
    lrc = files.get("lrc")
    if lrc and not os.path.isfile(lrc):
        lrc = None
    return files["gif"], files["audio"], lrc


# ---------------------------------------------------------------- main
def run(args):
    gif, audio_path, lrc = resolve_files(args.files)

    restore = lambda: None
    try:
        if args.wait:
            input("Ajuste o tamanho da janela e pressione Enter para começar... ")
        elif not args.no_big:
            restore = go_big()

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
                if quit_key_pressed():
                    break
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
    finally:
        restore()


def parse_args():
    ap = argparse.ArgumentParser(description="GIF em ASCII colorido com música e letra.")
    ap.add_argument("files", nargs="*", help=".gif, áudio e .lrc (qualquer ordem, opcional)")
    ap.add_argument("--lyric-rows", type=int, default=5, help="linhas reservadas para a letra")
    ap.add_argument("--offset", type=float, default=0.0,
                    help="segundos para atrasar a letra (negativo adianta)")
    ap.add_argument("--quant", type=int, default=0,
                    help="arredonda cores (ex: 7): frames mais leves em terminais grandes")
    ap.add_argument("--jitter", type=int, default=0,
                    help="sorteia caracteres vizinhos na rampa (ex: 2)")
    ap.add_argument("--no-contrast", action="store_true", help="desliga o autocontraste")
    ap.add_argument("--no-big", action="store_true", help="não tenta aumentar a janela")
    ap.add_argument("--wait", action="store_true", help="pede Enter antes de começar")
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
