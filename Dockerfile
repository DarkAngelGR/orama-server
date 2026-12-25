FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

# Apps2Samsung CLI signs and installs the TV app. A2S_VERSION is a release tag
# (for example v3.0.0-beta) or "latest": the newest release that ships the CLI.
ARG A2S_VERSION=latest
ENV A2S_VERSION=${A2S_VERSION}
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c 'import io,json,os,stat,tarfile,urllib.request; \
mach=os.uname().machine; rid={"x86_64":"linux-x64","amd64":"linux-x64","aarch64":"linux-arm64","arm64":"linux-arm64"}.get(mach); \
assert rid, "unsupported CPU "+mach; \
ver=os.environ.get("A2S_VERSION","latest"); \
api="https://api.github.com/repos/Apps2Samsung/Apps2Samsung/releases?per_page=30" if ver=="latest" else "https://api.github.com/repos/Apps2Samsung/Apps2Samsung/releases/tags/"+ver; \
req=urllib.request.Request(api, headers={"User-Agent":"Orama Server","Accept":"application/vnd.github+json"}); \
data=json.load(urllib.request.urlopen(req, timeout=60)); \
rels=data if isinstance(data, list) else [data]; \
urls=[a["browser_download_url"] for rel in rels if not rel.get("draft") for a in rel.get("assets",[]) if "-cli-" in a.get("name","") and a["name"].endswith("-"+rid+".tar.gz")]; \
assert urls, "no apps2samsung-cli "+rid+" download found"; \
print("Apps2Samsung CLI:", urls[0]); \
os.makedirs("/opt/apps2samsung", exist_ok=True); \
blob=urllib.request.urlopen(urls[0], timeout=180).read(); \
tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz").extractall("/opt/apps2samsung"); \
cli=next(os.path.join(root, name) for root, dirs, files in os.walk("/opt/apps2samsung") for name in files if name=="apps2samsung-cli"); \
os.chmod(cli, os.stat(cli).st_mode | stat.S_IEXEC); \
link="/usr/local/bin/apps2samsung-cli"; \
os.path.lexists(link) and os.remove(link); \
os.symlink(cli, link)'
COPY app.py watchlist.py ready.py discovery.py household.py companion.py manage.py lists.py avail.py approvals.py ui.html ui.css ui.js companion.html companion.css companion.js ./
COPY fonts ./fonts

VOLUME /data
EXPOSE 8789 8790

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8789'))" || exit 1

CMD ["python", "app.py"]
