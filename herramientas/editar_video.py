"""Quita silencios y quema subtítulos estilo "captions" en un video vertical.
uso: python3 editvid.py entrada.mp4 salida.mp4"""
import json, os, re, subprocess, sys
from faster_whisper import WhisperModel

src, dst = sys.argv[1], sys.argv[2]
work = os.path.join(os.path.dirname(os.path.abspath(dst)), '.work')
os.makedirs(work, exist_ok=True)
GAP, PRE, POST = 0.35, 0.10, 0.18   # silencio mínimo a cortar y margen antes/después de cada frase


def run(*a):
    subprocess.run(a, check=True)


probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', src]))
dur = float(probe['format']['duration'])
if not any(s['codec_type'] == 'audio' for s in probe['streams']):
    sys.exit('SIN_AUDIO')

wav = os.path.join(work, 'a.wav')
run('ffmpeg', '-v', 'error', '-y', '-i', src, '-ac', '1', '-ar', '16000', wav)
model = WhisperModel('small', device='cpu', compute_type='int8')
import wave, numpy as np
with wave.open(wav) as wf:
    pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768
segs, info = model.transcribe(pcm, language='es', word_timestamps=True, beam_size=5)
words = [w for s in segs for w in s.words if w.word.strip()]
if not words:
    sys.exit('SIN_VOZ')

# tramos con voz
keep = []
for w in words:
    a, b = max(0, w.start - PRE), min(dur, w.end + POST)
    if keep and a - keep[-1][1] < GAP:
        keep[-1][1] = max(keep[-1][1], b)
    else:
        keep.append([a, b])
for i in range(1, len(keep)):          # que los márgenes no se pisen
    if keep[i][0] < keep[i - 1][1]:
        keep[i][0] = keep[i - 1][1]


def remap(t):
    off = 0
    for a, b in keep:
        if t < a:
            return off
        if t <= b:
            return off + t - a
        off += b - a
    return off


# cortar y unir
n = len(keep)
fc = ''.join(f'[0:v]trim={a:.3f}:{b:.3f},setpts=PTS-STARTPTS[v{i}];[0:a]atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS,'
             f'afade=t=in:d=0.02,afade=t=out:st={max(0, b - a - 0.03):.3f}:d=0.03[a{i}];' for i, (a, b) in enumerate(keep))
fc += ''.join(f'[v{i}][a{i}]' for i in range(n)) + f'concat=n={n}:v=1:a=1[v][a]'
cut = os.path.join(work, 'cut.mp4')
run('ffmpeg', '-v', 'error', '-y', '-i', src, '-filter_complex', fc, '-map', '[v]', '-map', '[a]',
    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '16', '-c:a', 'aac', '-b:a', '192k', cut)
vs = next(s for s in json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', cut]))['streams'] if s['codec_type'] == 'video')
W, H = vs['width'], vs['height']

# subtítulos: grupos de hasta 3 palabras, la palabra que se dice en amarillo
ws = [dict(t=w.word.strip(), s=remap(w.start), e=remap(w.end)) for w in words]
groups, g = [], []
for i, w in enumerate(ws):
    g.append(w)
    gap_next = ws[i + 1]['s'] - w['e'] if i + 1 < len(ws) else 9
    if len(g) == 3 or re.search(r'[.,;:!?…]$', w['t']) or gap_next > 0.3 or sum(len(x['t']) for x in g) > 16:
        groups.append(g); g = []
if g:
    groups.append(g)


def ts(t):
    t = max(0, t); h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f'{h}:{m:02d}:{s:05.2f}'


def srt_t(t):
    ms = round(max(0, t) * 1000); return f'{ms//3600000:02d}:{ms//60000%60:02d}:{ms//1000%60:02d},{ms%1000:03d}'


def esc(t):
    return t.replace('\\', '').replace('{', '(').replace('}', ')')


fs = round(H * 0.052)
ass = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,Inter ExtraBold,{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,{round(fs*0.11)},{round(fs*0.05)},2,{round(W*0.08)},{round(W*0.08)},{round(H*0.28)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
for gi, grp in enumerate(groups):
    end_grp = groups[gi + 1][0]['s'] if gi + 1 < len(groups) and groups[gi + 1][0]['s'] - grp[-1]['e'] < 0.6 else grp[-1]['e'] + 0.25
    for k, w in enumerate(grp):
        a = w['s'] if k else grp[0]['s']
        b = grp[k + 1]['s'] if k + 1 < len(grp) else end_grp
        if b <= a:
            continue
        txt = ' '.join(('{\\c&H0AD6FF&}' + esc(x['t']) + '{\\c&HFFFFFF&}') if j == k else esc(x['t']) for j, x in enumerate(grp))
        pop = '{\\fscx92\\fscy92\\t(0,80,\\fscx100\\fscy100)}' if k == 0 else ''
        ass += f'Dialogue: 0,{ts(a)},{ts(b)},Cap,,0,0,0,,{pop}{txt}\n'
assp = os.path.join(work, 'subs.ass')
open(assp, 'w').write(ass)

run('ffmpeg', '-v', 'error', '-y', '-i', cut, '-vf', f'ass={assp}', '-c:v', 'libx264', '-preset', 'medium', '-crf', '19',
    '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart', dst)
srt = os.path.splitext(dst)[0] + '.srt'
with open(srt, 'w') as f:
    for i, grp in enumerate(groups, 1):
        f.write(f"{i}\n{srt_t(grp[0]['s'])} --> {srt_t(grp[-1]['e'])}\n{' '.join(x['t'] for x in grp)}\n\n")
print(json.dumps(dict(original=round(dur, 2), final=round(sum(b - a for a, b in keep), 2), cortes=n - 1,
                      texto=' '.join(x['t'] for x in ws))))
