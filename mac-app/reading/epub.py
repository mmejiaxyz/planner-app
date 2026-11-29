"""EPUB from a reading version (convert.py's JSON), for e-readers that take EPUB only (the Xteink catalog, Ereader.swift).
Standard library only; run as  python3 -I epub.py <reading.json> <out.epub> <title> <author>
Chapters start at level 1 headings and chapter numbers; a book with fewer than 5 of them is cut at level 2 headings instead.
Paragraphs, headings, block quotes, list items, italics, bold and note markers are kept; figures show as their caption, notes
the converter found go in a Notes chapter at the end. Running heads and page numbers are already gone from the reading version."""
import html, json, sys, uuid, zipfile

OK = lambda ch: (ch in '\t\n' or ord(ch) >= 32) and not 0xD800 <= ord(ch) <= 0xDFFF and ch not in '￾￿'
TAGS = {'i': ('<i>', '</i>'), 'b': ('<b>', '</b>'), 'bi': ('<b><i>', '</i></b>')}


def inline(b):
    """the block's text with its styles and note markers as tags; ranges are cut where they would overlap"""
    t, ev, spans = b['t'], {}, []
    for o, n, s in b.get('st', []):
        spans.append((o, o + n, TAGS.get(s, TAGS['i'])))
    for o, n, *_ in b.get('fn', []):
        spans.append((o, o + n, ('<sup>', '</sup>')))
    spans.sort(key=lambda x: (x[0], -x[1]))
    end = -1
    for a, z, (op, cl) in spans:
        if a < end or z <= a:
            continue
        ev.setdefault(a, []).append(op); ev.setdefault(z, []).insert(0, cl); end = z
    out = []
    for i, ch in enumerate(t):
        out += ev.get(i, [])
        out.append(html.escape(ch) if OK(ch) else ' ')
    out += ev.get(len(t), [])
    return ''.join(out).strip()


def chapters(d, title):
    blocks = [b for b in d.get('blocks', []) if b.get('t', '').strip()]
    tops = sum(1 for b in blocks if b['k'] == 'chap' or (b['k'] == 'h' and b.get('lv') == 1))
    split = 1 if tops >= 5 else 2
    chs, pend = [{'title': title, 'body': []}], None
    for b in blocks:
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
        x = inline(b)
        if k == 'h':
            n = min(6, lv + 1); body.append(f'<h{n}>{x}</h{n}>')
        elif k == 'q':
            body.append(f'<blockquote><p>{x}</p></blockquote>')
        elif k == 'fig':
            body.append(f'<p class="x"><i>[Figure] {x}</i></p>')
        elif k == 'li':
            body.append(f'<p class="x">{x}</p>')
        else:
            body.append(f'<p>{x}</p>')
    notes = d.get('notes') or []
    if notes:
        chs.append({'title': 'Notes', 'body': ['<h1>Notes</h1>'] + [
            '<p class="n"><sup>' + html.escape(str(n.get('m', ''))) + '</sup> ' + ''.join(html.escape(c) if OK(c) else ' ' for c in n.get('t', '')) + '</p>'
            for n in notes]})
    return chs


CSS = ('body{margin:0 .3em} p{margin:0;text-indent:1.2em;text-align:justify} h1,h2,h3,h4,h5,h6{text-indent:0;margin:1em 0 .5em}'
       ' blockquote{margin:.6em 1.2em} blockquote p,p.x,p.n{text-indent:0;margin:.3em 0} p.n{font-size:.85em}')


def write(src, out, title, author):
    d = json.load(open(src, encoding='utf-8'))
    chs = chapters(d, title)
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
        man, spine, nav, ncx = [], [], [], []
        for i, c in enumerate(chs):
            z.writestr(f'OEBPS/c{i}.xhtml', page(c), Z)
            t = e(c['title'][:120])
            man.append(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>'); spine.append(f'<itemref idref="c{i}"/>')
            nav.append(f'<li><a href="c{i}.xhtml">{t}</a></li>')
            ncx.append(f'<navPoint id="n{i}" playOrder="{i + 1}"><navLabel><text>{t}</text></navLabel><content src="c{i}.xhtml"/></navPoint>')
        z.writestr('OEBPS/nav.xhtml', '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                   '<head><title>Contents</title></head><body><nav epub:type="toc"><ol>' + ''.join(nav) + '</ol></nav></body></html>', Z)
        z.writestr('OEBPS/toc.ncx', f'<?xml version="1.0" encoding="utf-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head><meta name="dtb:uid" content="{uid}"/></head>'
                   f'<docTitle><text>{e(title)}</text></docTitle><navMap>' + ''.join(ncx) + '</navMap></ncx>', Z)
        z.writestr('OEBPS/content.opf', '<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                   f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:{uid}</dc:identifier><dc:title>{e(title)}</dc:title>'
                   f'<dc:creator>{e(author)}</dc:creator><dc:language>en</dc:language><meta property="dcterms:modified">2000-01-01T00:00:00Z</meta></metadata>'
                   '<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
                   '<item id="css" href="s.css" media-type="text/css"/>' + ''.join(man) + '</manifest><spine toc="ncx">' + ''.join(spine) + '</spine></package>', Z)
    import os
    os.replace(tmp, out)
    print(json.dumps({'ok': True, 'chapters': len(chs)}))


if __name__ == '__main__':
    try:
        write(*sys.argv[1:5])
    except Exception as x:
        print(json.dumps({'ok': False, 'error': str(x)})); sys.exit(1)
