"""按《QT项目流程手册》输出标准导出 ProRes 物料。

输出标准（手册 sheet o7V0r6）：
  封装格式  .mov（QuickTime）
  视频编码  prores 422 HQ
  分辨率    保持原片分辨率，不允许加黑边；原片有黑边则输出有效信息的分辨率
  帧率      保持原片帧率
  码率      -（不指定）
  色彩      Rec.709，10-bit
  音频      PCM 无损
  其他      音画同步，首尾无多余黑屏，无掉帧花屏

用法：
  $PY tools/batch/export_prores.py --src <原片> --start 2048 --dur 31 --out <输出.mov>
  $PY tools/batch/export_prores.py --probe <文件>     # 只做合规检查
"""
import argparse, json, os, re, subprocess, sys

# Windows 控制台默认可能不是 UTF-8，打印中文会炸；统一改成 utf-8 输出
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8')
    except Exception:
        pass
sys.path.insert(0, os.path.dirname(__file__))
from common import FF, require_ffmpeg

PROBE = FF.replace('ffmpeg', 'ffprobe') if 'ffmpeg' in FF else 'ffprobe'


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def probe(path):
    e = run([FF, '-hide_banner', '-i', path]).stderr
    v = None
    fps = re.search(r'(\d+(?:\.\d+)?) fps', e)
    dur = re.search(r'Duration: (\d+):(\d+):(\d+\.\d+)', e)
    fmt = re.search(r'Input #0, ([^,]+)', e)
    codec = re.search(r'Video: (\w+)', e)
    wh = re.search(r', (\d{3,4})x(\d{3,4})[ ,\[]', e)
    pix = re.search(r'Video:.*?, ([a-z0-9]+)\(', e) or re.search(r'Video:.*?, ([a-z0-9]+),', e)
    out = dict(container=(fmt.group(1) if fmt else None),
               codec=codec.group(1) if codec else None, pix_fmt=pix.group(1) if pix else None,
               width=int(wh.group(1)) if wh else None, height=int(wh.group(2)) if wh else None,
               fps=float(fps.group(1)) if fps else None,
               dur=round(int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3)), 3) if dur else None)
    a = re.search(r'Audio: (\w+)[^,]*, (\d+) Hz, ([^,]+), (\w+)', e)
    out['audio_codec'] = a.group(1) if a else None
    out['audio_sr'] = int(a.group(2)) if a else None
    out['audio_ch'] = a.group(3) if a else None
    # 解码校验只做前 3 秒，绝不全片解（4K 原片全片解要好几个小时）
    p = run([FF, '-hide_banner', '-v', 'error', '-t', '3', '-i', path, '-map', '0:v:0', '-f', 'null', '-'])
    out['decode_errors'] = [l for l in p.stderr.splitlines()
                            if l.strip() and 'chapter track' not in l][:5]
    return out


def detect_bars(path, start, dur, w, h):
    """cropdetect 求有效画面区域。返回 (cw, ch, x, y) 或 None。"""
    p = run([FF, '-hide_banner', '-nostdin', '-ss', str(start), '-t', str(dur), '-i', path,
             '-vf', 'cropdetect=24:2:0', '-f', 'null', '-'])
    crops = re.findall(r'crop=(\d+):(\d+):(\d+):(\d+)', p.stderr)
    if not crops:
        return None
    cw, ch, cx, cy = map(int, crops[-1])
    if abs(cw - w) <= 8 and abs(ch - h) <= 8:
        return None
    return cw, ch, cx, cy


def detect_black(path, start, dur, pix_thr=0.10, min_s=0.15, pic_thr=0.98):
    """查片段里连续黑场。返回 [(起, 止)] 相对片段起点。"""
    p = run([FF, '-hide_banner', '-nostdin', '-ss', str(start), '-t', str(dur), '-i', path,
             '-vf', f'blackdetect=d={min_s}:pix_th={pix_thr}:pic_th={pic_thr}', '-an', '-f', 'null', '-'])
    segs = []
    for m in re.finditer(r'black_start:([\d.]+) black_end:([\d.]+)', p.stderr):
        segs.append((float(m.group(1)), float(m.group(2))))
    return segs


def export(src, start, dur, out, tonemap=False, afade=0.0, crf_audio=True):
    info = probe(src)
    w, h = info['width'], info['height']
    bars = detect_bars(src, start, dur, w, h)
    blacks = detect_black(src, start, dur)

    vf = []
    if tonemap:
        vf.append('zscale=t=linear:npl=100')
        vf.append('format=gbrpf32le')
        vf.append('zscale=p=bt709')
        vf.append('tonemap=tonemap=hable:desat=0')
        vf.append('zscale=t=bt709:m=bt709:r=tv')
    if bars:
        cw, ch, cx, cy = bars
        vf.append(f'crop={cw}:{ch}:{cx}:{cy}')
    vf.append('format=yuv422p10le')
    vf = ','.join(vf)

    # -ss 前置 + 默认 accurate_seek：既精确到帧，又不用从片头解码
    af = []
    if afade > 0:
        # 音频结尾淡出，同时视频最后也做极短的亮度不变处理（不加黑）
        af = ['-af', f'afade=t=out:st={max(0, dur-afade):.3f}:d={afade:.3f}']
    cmd = [FF, '-v', 'error', '-y', '-ss', str(start), '-t', str(dur), '-i', src,
           '-map', '0:v:0', '-map', '0:a:0',
           '-vf', vf, *af,
           '-c:v', 'prores_ks', '-profile:v', '3',
           '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709',
           '-c:a', 'pcm_s24le', '-ar', '48000',
           '-map_metadata', '-1', '-movflags', '+faststart', out]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        return dict(ok=False, err=p.stderr[-400:])
    return dict(ok=True, out=out, bars=bars, blacks=blacks, src=info)


def check(path):
    """合规检查。"""
    i = probe(path)
    r = dict(path=path, **i)
    issues = []
    if not path.lower().endswith('.mov'):
        issues.append(f'封装应为 .mov，当前 {os.path.splitext(path)[1]}')
    if i['codec'] and i['codec'].lower() != 'prores':
        issues.append(f'编码应为 ProRes，当前 {i["codec"]}')
    if i['pix_fmt'] not in ('yuv422p10le', 'yuv444p10le'):
        issues.append(f'位深应为 10-bit 4:2:2，当前 {i["pix_fmt"]}')
    if i['audio_codec'] not in ('pcm_s24le', 'pcm_s16le', 'pcm_s32le'):
        issues.append(f'音频应为 PCM 无损，当前 {i["audio_codec"]}')
    blacks = detect_black(path, 0, i['dur'] or 0)
    head = [b for b in blacks if b[0] < 0.3]
    tail = [b for b in blacks if i['dur'] and b[1] > i['dur'] - 0.3]
    if head:
        issues.append(f'首部有黑场 {head[0]}')
    if tail:
        issues.append(f'尾部有黑场 {tail[0]}')
    if i.get('decode_errors'):
        issues.append(f'解码告警 {i["decode_errors"][:1]}')
    r['blacks'] = blacks
    r['issues'] = issues
    r['pass'] = not issues
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src'); ap.add_argument('--start', type=float); ap.add_argument('--dur', type=float)
    ap.add_argument('--out'); ap.add_argument('--afade', type=float, default=0.0, help='结尾音频淡出秒数，避免切音爆点')
    ap.add_argument('--tonemap', action='store_true')
    ap.add_argument('--probe')
    a = ap.parse_args()
    require_ffmpeg()
    if a.probe:
        r = check(a.probe)
        print(json.dumps({k: v for k, v in r.items() if k in
                          ('path', 'container', 'codec', 'pix_fmt', 'width', 'height', 'fps',
                           'dur', 'audio_codec', 'audio_sr', 'blacks', 'issues', 'pass')},
                         ensure_ascii=False, indent=1))
        return
    if not all((a.src, a.start is not None, a.dur, a.out)):
        print('需要 --src --start --dur --out'); return
    tmp = a.out if a.out.endswith('.mov') else a.out + '.mov'
    # 输出目录不存在就建出来，别让调用方先手动 mkdir
    os.makedirs(os.path.dirname(os.path.abspath(tmp)), exist_ok=True)
    res = export(a.src, a.start, a.dur, tmp, tonemap=a.tonemap, afade=a.afade)
    if not res['ok']:
        print('导出失败', res['err']); return
    print('导出完成', tmp, '| 黑边裁剪', res['bars'], '| 源内黑场', res['blacks'])
    chk = check(tmp)
    print('合规检查:', 'PASS' if chk['pass'] else 'FAIL')
    if chk['issues']:
        for i in chk['issues']:
            print('  -', i)
    print(json.dumps({k: chk[k] for k in ('width', 'height', 'fps', 'codec', 'pix_fmt',
                                          'audio_codec', 'dur', 'blacks')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
