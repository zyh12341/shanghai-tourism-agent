"""Start a temporary localhost mock server; always shut it down afterwards."""
import json,os,socket,subprocess,sys,time
from urllib.request import urlopen,Request
from core.config import ROOT


def main():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0));port=listener.getsockname()[1]
    env={**os.environ,'APP_MODE':'mock'}
    process=subprocess.Popen([sys.executable,'-m','uvicorn','main:app','--host','127.0.0.1','--port',str(port),'--log-level','warning'],cwd=str(ROOT),env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    base='http://127.0.0.1:'+str(port)
    try:
        for attempt in range(40):
            if process.poll() is not None: raise RuntimeError('Server exited before readiness')
            try:
                with urlopen(base+'/api/health',timeout=1) as r: health=json.load(r)
                break
            except OSError: time.sleep(0.25)
        else: raise RuntimeError('Server startup timed out')
        with urlopen(base,timeout=2) as r: assert b'Shanghai Travel' in r.read()
        data=json.dumps({'query':'Plan a Shanghai trip'}).encode()
        with urlopen(Request(base+'/api/chat',data=data,headers={'Content-Type':'application/json'}),timeout=5) as r: answer=json.load(r)
        assert health['mode']=='mock' and answer['data']['mode']=='mock'
        report={'status':'passed','type':'LOCAL_HTTP_MOCK','checks':['startup','health','html','chat'],'real_llm':False,'real_dify':False,'server_stopped_after_check':True}
        (ROOT/'docs/SERVER_CHECK.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(json.dumps(report))
    finally:
        process.terminate()
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: process.kill();process.wait()


if __name__=='__main__': main()
