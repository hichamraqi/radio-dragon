import os
import sys
import zipfile

ZIP = '/downloads/RadioDragon-1.0.zip'
SRC = '/home/sandbox/release/RadioDragon-1.0'

extras = ['README-ar.md', 'requirements.txt']
with zipfile.ZipFile(ZIP, 'a', zipfile.ZIP_DEFLATED) as zf:
    have = set(zf.namelist())
    for name in extras:
        if name in have:
            continue
        zf.write(os.path.join(SRC, name), name)

with zipfile.ZipFile(ZIP) as zf:
    for info in zf.infolist():
        print('%-24s %7d' % (info.filename, info.file_size))
print('total', os.path.getsize(ZIP))
