#!/usr/bin/env python3
"""B站视频搜索召回。用 batch1/secrets/bili_cookies.txt（tools/bili_auth.sh 导出）调用 web 搜索接口。

用法：
  search.py --track A --query "交响乐 现场" --pages 2 --out batch1/recall/raw.jsonl
每行输出一条：{bvid,title,author,mid,duration_s,play,danmaku,pubdate,tag,typename,track,query}
只读接口；遇到风控（code!=0 或 HTTP 412）记日志并停止该查询，不重试轰炸。
"""
import argparse, http.cookiejar, json, os, re, sys, time, urllib.parse, urllib.request, hashlib

# Windows 控制台默认可能不是 UTF-8，打印中文会炸；统一改成 utf-8 输出
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8')
    except Exception:
        pass
from functools import reduce

# 工作区根目录：默认取本文件上两级目录，可用环境变量 QT_ROOT 覆盖
ROOT = os.environ.get('QT_ROOT') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# B站 cookie（Netscape 格式）：默认工作区下 batch1/secrets/bili_cookies.txt，可用 QT_COOKIE 覆盖
CK = os.environ.get('QT_COOKIE') or f'{ROOT}/batch1/secrets/bili_cookies.txt'
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0 Safari/537.36 Edg/131.0')

MIXIN = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39,
         12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63,
         57, 62, 11, 36, 20, 34, 44, 52]


def opener():
    """有 cookie 就用 cookie（配额更宽），没有就用匿名。

    匿名也能搜索：nav 接口虽然返回未登录，但照样给出 wbi_img，用来签名即可。
    只是量大时更容易撞风控，需要更高配额再按 README 导 cookie。
    """
    if os.path.exists(CK):
        cj = http.cookiejar.MozillaCookieJar(CK)
        cj.load(ignore_discard=True, ignore_expires=True)
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    else:
        op = urllib.request.build_opener()
        print(f'[提示] 没用 cookie（{CK} 不存在），本次匿名请求。'
              f'量大会更容易被风控，需要更高配额请按 README 导出 cookie。',
              file=sys.stderr)
    op.addheaders = [('User-Agent', UA), ('Referer', 'https://www.bilibili.com/')]
    return op


def get_json(op, url):
    with op.open(url, timeout=20) as r:
        return json.loads(r.read().decode('utf-8'))


def wbi_key(op):
    d = get_json(op, 'https://api.bilibili.com/x/web-interface/nav')['data']['wbi_img']
    raw = d['img_url'].rsplit('/', 1)[1].split('.')[0] + d['sub_url'].rsplit('/', 1)[1].split('.')[0]
    return reduce(lambda s, i: s + raw[i], MIXIN, '')[:32]


def sign(params, key):
    params = dict(params, wts=int(time.time()))
    params = {k: re.sub(r"[!'()*]", '', str(v)) for k, v in sorted(params.items())}
    q = urllib.parse.urlencode(params)
    params['w_rid'] = hashlib.md5((q + key).encode()).hexdigest()
    return urllib.parse.urlencode(params)


def dur(s):
    p = [int(x) for x in str(s).split(':') if x.isdigit()]
    t = 0
    for x in p:
        t = t * 60 + x
    return t


def clean(t):
    return re.sub(r'<[^>]+>', '', t or '').replace('&amp;', '&').replace('&quot;', '"')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--track', required=True)
    ap.add_argument('--query', required=True)
    ap.add_argument('--pages', type=int, default=1)
    ap.add_argument('--order', default='totalrank')  # totalrank | click | pubdate
    ap.add_argument('--out', required=True)
    ap.add_argument('--sleep', type=float, default=2.5)
    a = ap.parse_args()
    op = opener()
    key = wbi_key(op)
    n = 0
    # --out 的父目录不存在就建出来，别让调用方先手动 mkdir
    outdir = os.path.dirname(os.path.abspath(a.out))
    os.makedirs(outdir, exist_ok=True)
    with open(a.out, 'a', encoding='utf-8') as f:
        for page in range(1, a.pages + 1):
            qs = sign({'search_type': 'video', 'keyword': a.query, 'page': page, 'order': a.order}, key)
            try:
                d = get_json(op, 'https://api.bilibili.com/x/web-interface/wbi/search/type?' + qs)
            except Exception as e:
                print(f'STOP {a.query} p{page}: {e}', file=sys.stderr)
                break
            if d.get('code') != 0:
                print(f'STOP {a.query} p{page}: code={d.get("code")} {d.get("message")}', file=sys.stderr)
                break
            res = (d.get('data') or {}).get('result') or []
            for r in res:
                rec = dict(bvid=r.get('bvid'), title=clean(r.get('title')), author=r.get('author'), mid=r.get('mid'),
                           duration_s=dur(r.get('duration')), play=r.get('play'), danmaku=r.get('video_review'),
                           pubdate=r.get('pubdate'), tag=r.get('tag'), typename=r.get('typename'),
                           track=a.track, query=a.query)
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
                n += 1
            if not res:
                break
            time.sleep(a.sleep)
    print(f'{a.track}\t{a.query}\t{n}')


if __name__ == '__main__':
    main()
