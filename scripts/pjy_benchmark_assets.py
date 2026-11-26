"""Audit pinned upstream asset manifests without downloading task archives."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import urlopen
from trustrsi.integrations.flashrsi.assets import prepared_profiles
from trustrsi.integrations.flashrsi import native_inventory
from trustrsi.provider import write_json


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    native=prepared_profiles();REPO=native['repo'];REVISION=native['revision'];PROFILES=native['profiles']
    args.output.mkdir(parents=True,exist_ok=True)
    base=f'https://huggingface.co/datasets/{REPO}/resolve/{REVISION}/'
    def download(path):
        with urlopen(base+path,timeout=20) as response:raw=response.read(8000001)
        if len(raw)>8000000:raise ValueError('Metadata exceeds bound')
        return json.loads(raw),sha256(raw).hexdigest(),raw
    try:
        catalog,checksum,raw=download('metadata/catalog.json')
    except Exception as error:
        write_json(args.output/'summary.json',{'repo':REPO,'revision':REVISION,'status':'catalog_unavailable',
                   'reason':str(error)[:500],'model_calls':0,'profiles':[]})
        raise SystemExit(1)
    (args.output/'catalog.json').write_bytes(raw)
    entries={e['name']:e for e in catalog['configurations'] if e['kind']=='experiment'}
    def audit(profile):
        benchmark=PROFILES[profile][0];row={'profile':profile,'benchmark':benchmark,'status':'not_verified'}
        try:
            directory=entries[profile]['directory'] if profile!='searchqa' else 'searchqa'
            if '..' in Path(directory).parts or Path(directory).is_absolute():raise ValueError('Unsafe metadata path')
            manifest,digest,raw=download(directory+'/manifest.json')
            (args.output/(profile+'.json')).write_bytes(raw)
            row.update(status='manifest_verified',url=base+directory+'/manifest.json',sha256=digest,
                       counts=manifest.get('counts'),files=manifest.get('files'),runtime_verified=False)
        except Exception as error:row.update(status='metadata_unavailable',reason=str(error)[:500])
        return row
    with ThreadPoolExecutor(max_workers=4) as pool:rows=list(pool.map(audit,PROFILES))
    mapped={r['benchmark'] for r in rows}
    rows.extend({'benchmark':name,'status':'no_prepared_profile','runtime_verified':False}
                for name in native_inventory()['benchmarks'] if name not in mapped)
    write_json(args.output/'summary.json',{'repo':REPO,'revision':REVISION,'catalog_sha256':checksum,
               'model_calls':0,'task_archives_downloaded':False,'profiles':rows})
    print(json.dumps({'profiles':len(rows),'verified':sum(r['status']=='manifest_verified' for r in rows)}))

if __name__=='__main__':main()
