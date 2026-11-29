"""EPUB from a reading version (convert.py's JSON), for e-readers that take EPUB only (the Xteink catalog, Ereader.swift).
Standard library only; run as  python3 -I epub.py <reading.json> <out.epub> <title> <author>
Chapters start at level 1 headings and chapter numbers; a book with fewer than 5 of them is cut at level 2 headings instead.
Paragraphs, headings, block quotes, list items, italics, bold and note markers are kept; figures are pictures (the JPEGs Reading.addFigures cut from the pages) with their caption, notes
the converter found go in a Notes chapter at the end, linked from their markers. Running heads and page numbers are already gone.
E-readers draw this on their own (29 Nov 2026, the user's report from the Xteink: "Text runs together, Quotes merging with text,
notes numers too big or missplaced"), so what the reading version leaves joined is told apart here from the line positions, without
changing the reading version: a paragraph starts after a line that ends a sentence and is short, or before an indented line; two or
more lines inset on both sides are a quote (set smaller); note numbers stuck to a word ("network.12") or set off after a sentence ("it is. 2 Seb") are raised."""
import base64, html, json, os, re, subprocess, sys, tempfile, uuid, zipfile
from collections import Counter

OK = lambda ch: (ch in '\t\n' or ord(ch) >= 32) and not 0xD800 <= ord(ch) <= 0xDFFF and ch not in '￾￿'
TAGS = {'i': ('<i>', '</i>'), 'b': ('<b>', '</b>'), 'bi': ('<b><i>', '</i></b>')}


END = re.compile(r'[.!?:…]["”’»)\]]*\d{0,3}\s*$')
CAPTION = re.compile(r'^\s*(Figure|Fig\.|Plate|Image|Illustration|Abbildung|Abb\.)\s*[\dIVX]', re.I)
NOTE_LINE = re.compile(r'^\s*(\d{1,3}[.)]?\s|\*|†|Source:|Figure|Fig\.|Table)')
# a note number stuck to the end of a word or sentence: not page or volume numbers ("p.82", "Vol.59"), not years
# or set off by spaces after the end of a sentence ("how old it is. 2 Seb Franklin"): raised, the space before it dropped
SPACED = re.compile(r'(?<=[a-z][.,;:”’")])( )(\d{1,3})(?= [A-Z“‘"(])')
GLUED = re.compile(r'(?<![0-9])(?<!\bp\.)(?<!\bpp\.)(?<!\bch\.)(?<!\bNo\.)(?<!\bno\.)(?<!\bVol\.)(?<!\bvol\.)(?<=[a-z][a-z.,;:”’")])(\d{1,3})(?=\s|$)')


def margins(d):
    """per page: the body text's left edge (most common line start) and right edge (90th percentile line end)"""
    xs, rs = {}, {}
    for b in d.get('blocks', []):
        if b['k'] not in ('p', 'q', 'li'):
            continue
        for r in b.get('r', []):
            for o, x0, y0, x1, y1 in r.get('ln', []):
                xs.setdefault(r['pg'], []).append(round(x0)); rs.setdefault(r['pg'], []).append(x1)
    out = {}
    for pg, v in xs.items():
        rr = sorted(rs[pg])
        out[pg] = (Counter(v).most_common(1)[0][0], rr[int(len(rr) * 0.9)])
    return out


def pieces(b, M):
    """a paragraph block cut into [(kind, start, end)]: paragraphs ('p') and quotes ('q'), from its lines' positions"""
    t = b['t']
    lines = [(r['pg'], *l) for r in b.get('r', []) for l in r.get('ln', [])]
    n = len(lines)
    if n < 2 or b['k'] != 'p':
        return [(b['k'], 0, len(t))]
    info = []
    for i, (pg, o, x0, y0, x1, y1) in enumerate(lines):
        left, right = M.get(pg, (x0, x1))
        end = lines[i + 1][1] if i + 1 < n else len(t)
        info.append({'o': o, 'end': end, 'ind': x0 - left, 'rin': right - x1, 'w': max(1, right - left), 'txt': t[o:end]})
    starts = {0}
    for i in range(1, n):
        p, c = info[i - 1], info[i]
        if END.search(p['txt']) and (p['rin'] > c['w'] * 0.12 or 6 < c['ind'] < 40):
            starts.add(i)
    kinds = ['p'] * n
    inset = [12 <= l['ind'] < l['w'] * 0.4 for l in info]
    i = 0
    while i < n:
        if not inset[i]:
            i += 1; continue
        j = i
        while j + 1 < n and inset[j + 1]:
            j += 1
        run = list(range(i, j + 1))
        text = t[info[i]['o']:info[j]['end']]
        if (j > i and sum(1 for k in run[:-1] if info[k]['rin'] >= 10) >= max(1, (j - i) // 2)
                and len(text) >= 120 and not NOTE_LINE.match(text)):
            for k in run:
                kinds[k] = 'q'
            starts.add(i)
            if j + 1 < n:
                starts.add(j + 1)
        i = j + 1
    ss = sorted(starts)
    return [(kinds[a], info[a]['o'], info[z - 1]['end']) for a, z in zip(ss, ss[1:] + [n])]


def inline(b, a=0, z=None, notes=False):
    """the text of b between a and z, with its styles and note markers as tags; ranges are cut where they would overlap"""
    t = b['t']
    z = len(t) if z is None else z
    ev, spans = {}, []
    for o, n, s in b.get('st', []):
        spans.append((o, o + n, TAGS.get(s, TAGS['i'])))
    marked = set()
    for f in b.get('fn', []):
        o, n = f[0], f[1]
        ni = f[2] if len(f) > 2 else None
        link = notes and isinstance(ni, int)
        spans.append((o, o + n, (('<a href="notes.xhtml#n%d">' % ni) + '<sup>', '</sup></a>') if link else ('<sup>', '</sup>')))
        marked.update(range(o, o + n))
    for m in GLUED.finditer(t):
        if not marked.intersection(range(m.start(), m.end())):
            spans.append((m.start(), m.end(), ('<sup>', '</sup>')))
    drop = set()
    for m in SPACED.finditer(t):
        if not marked.intersection(range(m.start(2), m.end(2))):
            spans.append((m.start(2), m.end(2), ('<sup>', '</sup>'))); drop.add(m.start(1))
    spans.sort(key=lambda x: (x[0], -x[1]))
    end = -1
    for s0, s1, (op, cl) in spans:
        s0, s1 = max(s0, a), min(s1, z)
        if s0 < end or s1 <= s0:
            continue
        ev.setdefault(s0, []).append(op); ev.setdefault(s1, []).insert(0, cl); end = s1
    out = []
    for i in range(a, z):
        out += ev.get(i, [])
        if i in drop:
            continue
        ch = t[i]
        out.append(html.escape(ch) if OK(ch) else ' ')
    out += ev.get(z, [])
    return ''.join(out).strip()


def chapters(d, title):
    blocks = [b for b in d.get('blocks', []) if b.get('t', '').strip() or b.get('img')]
    tops = sum(1 for b in blocks if b['k'] == 'chap' or (b['k'] == 'h' and b.get('lv') == 1))
    split = 1 if tops >= 5 else 2
    chs, pend, M, has_notes, figs = [{'title': title, 'body': []}], None, margins(d), bool(d.get('notes')), []
    cut = {}   # a caption taken from the block after a picture: id(block) -> where the rest of that block starts
    for bi, b in enumerate(blocks):
        k, lv = b['k'], b.get('lv') or 2
        if k == 'chap':
            pend = b['t'].strip(); continue
        if k == 'h' and (lv <= split or pend):
            name = ('Chapter ' + pend + ': ' if pend else '') + b['t'].strip()
            pend = None
            if chs[-1]['body']:
                chs.append({'title': name, 'body': []})
            else:
                chs[-1]['title'] = name
            chs[-1]['body'].append('<h1>' + inline(b) + '</h1>'); continue
        body = chs[-1]['body']
        if pend:
            body.append('<h1>' + html.escape(pend) + '</h1>'); pend = None
        if k in ('p', 'q') and id(b) in cut:
            if cut[id(b)] >= len(b['t'].rstrip()):
                continue
        if k == 'p':
            for kind, a, z in pieces(b, M):
                if a < cut.get(id(b), 0):
                    continue
                x = inline(b, a, z, has_notes)
                if x:
                    body.append(f'<blockquote><p><small>{x}</small></p></blockquote>' if kind == 'q' else f'<p>{x}</p>')
            continue
        x = inline(b, notes=has_notes)
        if k == 'h':
            n = min(6, lv + 1); body.append(f'<h{n}>{x}</h{n}>')
        elif k == 'q':
            body.append(f'<blockquote><p><small>{x}</small></p></blockquote>')
        elif k == 'fig':
            nb = blocks[bi + 1] if bi + 1 < len(blocks) else None
            if b.get('img') and not x and nb is not None and nb['k'] in ('p', 'q') and CAPTION.match(nb['t']):
                # the caption is the next block (or its first piece, when the reading version ran it into the text)
                a0, z0 = pieces(nb, M)[0][1:] if nb['k'] == 'p' else (0, len(nb['t']))
                x, cut[id(nb)] = inline(nb, a0, z0, has_notes), z0
            cap = f'<p class="x"><small>{x}</small></p>' if x else ''
            if b.get('img'):
                figs.append(b['img'])
                body.append(f'<div><img src="img/f{len(figs)}.jpg" alt="Figure {len(figs)}"/>{cap}</div>')
            elif x:
                body.append(f'<p class="x"><small><i>[Figure]</i> {x}</small></p>')
        elif k == 'li':
            body.append(f'<p class="x">{x}</p>')
        else:
            body.append(f'<p>{x}</p>')
    notes = d.get('notes') or []
    if notes:
        chs.append({'title': 'Notes', 'file': 'notes', 'body': ['<h1>Notes</h1>'] + [
            f'<p class="n" id="n{i}"><small>' + html.escape(str(n.get('m', ''))) + ' ' + ''.join(html.escape(c) if OK(c) else ' ' for c in n.get('t', '')) + '</small></p>'
            for i, n in enumerate(notes)]})
    return chs, figs


GRAY = '/System/Library/ColorSync/Profiles/Generic Gray Gamma 2.2 Profile.icc'


def small_jpeg(data, side=480):
    """figures for a small grey e-ink screen (29 Nov 2026, the user's words: "can be compressed the device its 4\""; the Xteink X4
    is 480 x 800): at most 480 px a side, grey, JPEG quality 50, with macOS's sips; the original when that fails"""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            a, z = os.path.join(tmp, 'a.jpg'), os.path.join(tmp, 'b.jpg')
            open(a, 'wb').write(data)
            gray = ['-m', GRAY] if os.path.exists(GRAY) else []
            subprocess.run(['/usr/bin/sips', '-Z', str(side), *gray, '-s', 'format', 'jpeg', '-s', 'formatOptions', '50', a, '--out', z],
                           check=True, capture_output=True, timeout=30)
            out = open(z, 'rb').read()
            return out if 0 < len(out) < len(data) else data
    except Exception:
        return data


CSS = ('body{margin:0 .3em} p{margin:0;text-indent:1.2em;text-align:justify} h1,h2,h3,h4,h5,h6{text-indent:0;margin:1em 0 .5em}'
       ' img{max-width:100%} blockquote{margin:.8em 1.5em} blockquote p,p.x,p.n{text-indent:0;margin:.3em 0} sup{font-size:.7em}')


def write(src, out, title, author):
    d = json.load(open(src, encoding='utf-8'))
    chs, figs = chapters(d, title)
    uid = uuid.uuid5(uuid.NAMESPACE_URL, 'planner:' + title + '|' + author)
    e = html.escape
    page = lambda c: ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'
                      + e(c['title']) + '</title><link rel="stylesheet" href="s.css"/></head><body>' + ''.join(c['body']) + '</body></html>')
    tmp = out + '.part'
    with zipfile.ZipFile(tmp, 'w') as z:
        z.writestr(zipfile.ZipInfo('mimetype'), 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        Z = zipfile.ZIP_DEFLATED
        z.writestr('META-INF/container.xml', '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>', Z)
        z.writestr('OEBPS/s.css', CSS, Z)
        for i, b64 in enumerate(figs, 1):
            z.writestr(f'OEBPS/img/f{i}.jpg', small_jpeg(base64.b64decode(b64)), zipfile.ZIP_STORED)
        man, spine, nav, ncx = [], [], [], []
        for i, c in enumerate(chs):
            fn = c.get('file') or f'c{i}'
            z.writestr(f'OEBPS/{fn}.xhtml', page(c), Z)
            t = e(c['title'][:120])
            man.append(f'<item id="{fn}" href="{fn}.xhtml" media-type="application/xhtml+xml"/>'); spine.append(f'<itemref idref="{fn}"/>')
            nav.append(f'<li><a href="{fn}.xhtml">{t}</a></li>')
            ncx.append(f'<navPoint id="p{i}" playOrder="{i + 1}"><navLabel><text>{t}</text></navLabel><content src="{fn}.xhtml"/></navPoint>')
        z.writestr('OEBPS/nav.xhtml', '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                   '<head><title>Contents</title></head><body><nav epub:type="toc"><ol>' + ''.join(nav) + '</ol></nav></body></html>', Z)
        z.writestr('OEBPS/toc.ncx', f'<?xml version="1.0" encoding="utf-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head><meta name="dtb:uid" content="{uid}"/></head>'
                   f'<docTitle><text>{e(title)}</text></docTitle><navMap>' + ''.join(ncx) + '</navMap></ncx>', Z)
        z.writestr('OEBPS/content.opf', '<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                   f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:{uid}</dc:identifier><dc:title>{e(title)}</dc:title>'
                   f'<dc:creator>{e(author)}</dc:creator><dc:language>en</dc:language><meta property="dcterms:modified">2000-01-01T00:00:00Z</meta></metadata>'
                   '<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
                   '<item id="css" href="s.css" media-type="text/css"/>' + ''.join(man)
                   + ''.join(f'<item id="f{i}" href="img/f{i}.jpg" media-type="image/jpeg"/>' for i in range(1, len(figs) + 1)) + '</manifest><spine toc="ncx">' + ''.join(spine) + '</spine></package>', Z)
    os.replace(tmp, out)
    print(json.dumps({'ok': True, 'chapters': len(chs)}))


if __name__ == '__main__':
    try:
        write(*sys.argv[1:5])
    except Exception as x:
        print(json.dumps({'ok': False, 'error': str(x)})); sys.exit(1)
