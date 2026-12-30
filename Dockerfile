FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

# Apps2Samsung CLI signs and installs the TV app. Pinned to v3.3.1.
ARG A2S_VERSION=v3.3.1
ENV A2S_VERSION=${A2S_VERSION}
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c 'import hashlib,io,os,stat,tarfile,urllib.request; \
assert os.environ.get("A2S_VERSION","v3.3.1")=="v3.3.1", "A2S_VERSION is pinned to v3.3.1"; \
mach=os.uname().machine; rid={"x86_64":"linux-x64","amd64":"linux-x64","aarch64":"linux-arm64","arm64":"linux-arm64"}.get(mach); \
assert rid, "unsupported CPU "+mach; \
hashes={"linux-x64":"385cffe090e76ae956160fc20bef339608e7564dd404e793b4f95616ae448375","linux-arm64":"377de9d64156d1fed7ed71327983db5d2932710f3d28121d01360eef0474702b"}; \
url="https://github.com/Apps2Samsung/Apps2Samsung/releases/download/v3.3.1/Apps2Samsung.Cli-v3.3.1-"+rid+".tar.gz"; \
print("Apps2Samsung CLI:", url); \
blob=urllib.request.urlopen(url, timeout=180).read(); \
digest=hashlib.sha256(blob).hexdigest(); \
assert digest==hashes[rid], "Apps2Samsung CLI sha256 mismatch"; \
os.makedirs("/opt/apps2samsung", exist_ok=True); \
tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz").extractall("/opt/apps2samsung", filter="data"); \
cli=next(os.path.join(root, name) for root, dirs, files in os.walk("/opt/apps2samsung") for name in files if name=="apps2samsung-cli"); \
os.chmod(cli, os.stat(cli).st_mode | stat.S_IEXEC); \
link="/usr/local/bin/apps2samsung-cli"; \
os.path.lexists(link) and os.remove(link); \
os.symlink(cli, link)'
COPY app.py updater.py watchlist.py ready.py discovery.py household.py companion.py manage.py lists.py avail.py approvals.py status.py ui.html ui.css ui.js companion.html companion.css companion.js ./
COPY fonts ./fonts

VOLUME /data
EXPOSE 8789 8790

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8789'))" || exit 1

CMD ["python", "app.py"]
