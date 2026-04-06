import json
import os
import socket
import subprocess
import time
import urllib.parse
import concurrent.futures
import boto3

lambda_client = boto3.client("lambda")
ec2_client  = boto3.client("ec2",  region_name=os.environ.get("MY_REGION"))
ssm_client  = boto3.client("ssm",  region_name=os.environ.get("MY_REGION"))

CA_BUNDLE_PATH = "/tmp/ca-bundle.pem"
_ca_bundle_loaded = False

def load_ca_bundle():
    global _ca_bundle_loaded
    if _ca_bundle_loaded:
        return
    param_name = os.environ.get("CA_BUNDLE_SSM_PARAM", "/connectivity-test/ca-bundle")
    try:
        resp = ssm_client.get_parameter(Name=param_name, WithDecryption=True)
        with open(CA_BUNDLE_PATH, "w") as f:
            f.write(resp["Parameter"]["Value"])
        _ca_bundle_loaded = True
    except Exception as e:
        # Non-fatal — falls back to default CA store
        print(f"Warning: could not load CA bundle from SSM ({param_name}): {e}")


# Cached at cold start — describe calls happen once per container lifetime
_identity_cache = None

# Check which optional binaries are available
def _check_binary(name: str) -> bool:
    import shutil
    return shutil.which(name) is not None

AVAILABLE_BINARIES = {
    "mtr":         _check_binary("mtr"),
    "traceroute":  _check_binary("traceroute"),
    "nslookup":    _check_binary("nslookup"),
    "dig":         _check_binary("dig"),
}

def get_identity() -> dict:
    global _identity_cache
    load_ca_bundle()
    if _identity_cache:
        return _identity_cache

    subnet_id = os.environ.get("MY_SUBNET_ID", "unknown")
    vpc_id    = os.environ.get("MY_VPC_ID", "unknown")
    region    = os.environ.get("MY_REGION", "unknown")

    identity = {
        "region":      region,
        "vpc_id":      vpc_id,
        "vpc_name":    "",
        "vpc_cidr":    "",
        "subnet_id":   subnet_id,
        "subnet_name": "",
        "subnet_cidr": "",
        "origin_ip":   "",
    }

    def tag_name(tags):
        for t in (tags or []):
            if t["Key"] == "Name":
                return t["Value"]
        return ""

    try:
        import urllib.request
        resp = urllib.request.urlopen("http://169.254.169.254/latest/meta-data/local-ipv4", timeout=2)
        identity["origin_ip"] = resp.read().decode().strip()
    except Exception:
        identity["origin_ip"] = ""

    try:
        resp = ec2_client.describe_subnets(SubnetIds=[subnet_id])
        subnet = resp["Subnets"][0]
        identity["subnet_cidr"] = subnet.get("CidrBlock", "")
        identity["subnet_name"] = tag_name(subnet.get("Tags", []))
    except Exception:
        pass

    try:
        resp = ec2_client.describe_vpcs(VpcIds=[vpc_id])
        vpc = resp["Vpcs"][0]
        identity["vpc_cidr"] = vpc.get("CidrBlock", "")
        identity["vpc_name"] = tag_name(vpc.get("Tags", []))
    except Exception:
        pass

    _identity_cache = identity
    return identity


def regional_client(arn: str):
    """Return a Lambda client for the region embedded in the ARN."""
    region = arn.split(":")[3]
    return boto3.client("lambda", region_name=region)

# ---------------------------------------------------------------------------
# Input parsing
# ---------------------------------------------------------------------------

def parse_target(raw: str) -> dict:
    """
    Accepts:
      - full URL:  https://host:8080/path
      - host:port: host:443
      - bare host: host or IP
    Returns canonical dict used by all tests.
    """
    raw = raw.strip()

    # urllib needs a scheme to parse correctly
    if "://" not in raw:
        raw_for_parse = "placeholder://" + raw
    else:
        raw_for_parse = raw

    parsed = urllib.parse.urlparse(raw_for_parse)

    scheme = None if parsed.scheme == "placeholder" else parsed.scheme
    host = parsed.hostname
    port = parsed.port  # None if not in string
    path = parsed.path if parsed.path else "/"

    # rebuild a curl-able url
    if scheme:
        curl_url = urllib.parse.urlunparse((scheme, parsed.netloc, path, "", "", ""))
    elif port:
        curl_url = f"http://{host}:{port}{path}"
    else:
        curl_url = f"http://{host}{path}"

    return {
        "original": raw,
        "host": host,
        "port": port,
        "scheme": scheme,
        "path": path,
        "curl_url": curl_url,
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_nslookup(host: str) -> dict:
    try:
        result = subprocess.run(
            ["nslookup", host],
            capture_output=True, text=True, timeout=10
        )
        return {
            "success": result.returncode == 0,
            "output": result.stdout.strip() or result.stderr.strip(),
        }
    except Exception as e:
        return {"success": False, "output": str(e)}


def test_curl(url: str) -> dict:
    try:
        import requests
        start = time.monotonic()
        resp = requests.get(url, timeout=10, allow_redirects=True, verify=False)
        elapsed = round((time.monotonic() - start) * 1000)
        return {
            "success": True,
            "status_code": resp.status_code,
            "latency_ms": elapsed,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


def test_ports(host: str, ports: list[int]) -> dict:
    results = {}
    for port in ports:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5)
            result = sock.connect_ex((host, port))
            sock.close()
            results[port] = "open" if result == 0 else "closed"
        except Exception as e:
            results[port] = f"error: {e}"
    return results



def test_dig(host: str) -> dict:
    try:
        result = subprocess.run(
            ["dig", "+nocmd", "+noall", "+answer", "+stats", host],
            capture_output=True, text=True, timeout=10
        )
        return {
            "success": result.returncode == 0,
            "output": result.stdout.strip() or result.stderr.strip(),
        }
    except Exception as e:
        return {"success": False, "output": str(e)}


def test_dig_trace(host: str) -> dict:
    try:
        result = subprocess.run(
            ["dig", "+trace", "+nodnssec", host],
            capture_output=True, text=True, timeout=20
        )
        return {
            "success": result.returncode == 0,
            "output": result.stdout.strip() or result.stderr.strip(),
        }
    except Exception as e:
        return {"success": False, "output": str(e)}


def test_traceroute(host: str) -> dict:
    try:
        result = subprocess.run(
            ["traceroute", "-n", "-m", "15", "-w", "2", host],
            capture_output=True, text=True, timeout=45
        )
        return {
            "success": result.returncode == 0,
            "output": result.stdout.strip() or result.stderr.strip(),
        }
    except Exception as e:
        return {"success": False, "output": str(e)}


def test_mtr(host: str) -> dict:
    try:
        result = subprocess.run(
            ["mtr", "--report", "--report-cycles", "3", "--no-dns", host],
            capture_output=True, text=True, timeout=45
        )
        return {
            "success": result.returncode == 0,
            "output": result.stdout.strip() or result.stderr.strip(),
        }
    except Exception as e:
        return {"success": False, "output": str(e)}


def test_tls(host: str, port: int = 443) -> dict:
    import ssl, datetime
    try:
        if _ca_bundle_loaded:
            ctx = ssl.create_default_context(cafile=CA_BUNDLE_PATH)
        else:
            ctx = ssl.create_default_context()
        with ctx.wrap_socket(socket.socket(), server_hostname=host) as s:
            s.settimeout(10)
            s.connect((host, port))
            cert = s.getpeercert()
            tls_version = s.version()
        not_after = datetime.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z")
        days_left = (not_after - datetime.datetime.utcnow()).days
        subject = dict(x[0] for x in cert.get("subject", []))
        issuer = dict(x[0] for x in cert.get("issuer", []))
        return {
            "success": True,
            "tls_version": tls_version,
            "expires": cert["notAfter"],
            "days_left": days_left,
            "subject_cn": subject.get("commonName", ""),
            "issuer_cn": issuer.get("commonName", ""),
            "expired": days_left < 0,
        }
    except ssl.SSLCertVerificationError as e:
        return {"success": False, "error": f"cert verification failed: {e}"}
    except Exception as e:
        return {"success": False, "error": str(e)}

# ---------------------------------------------------------------------------
# DNS resolved IP parser
# ---------------------------------------------------------------------------

def _parse_resolved_ip(nslookup_out: str, dig_out: str, host: str) -> str:
    import re
    # Try dig output first — format: "host. TTL IN A x.x.x.x"
    for line in dig_out.splitlines():
        m = re.search(r'IN\s+A\s+([\d.]+)', line)
        if m:
            return m.group(1)
    # Fall back to nslookup output — format: "Address: x.x.x.x"
    for line in nslookup_out.splitlines():
        line = line.strip()
        if line.startswith("Address:") and not line.endswith("#53"):
            m = re.search(r'([\d.]+)', line)
            if m:
                return m.group(1)
    # Last resort — resolve directly
    try:
        return socket.gethostbyname(host)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Local test runner
# ---------------------------------------------------------------------------

def run_local_tests(target: dict, ports: list[int], tests: list[str] = None) -> dict:
    run = set(tests) if tests else {"nslookup", "curl", "ports", "dig", "dig_trace", "traceroute", "mtr", "tls"}

    source = dict(get_identity())

    # Build task map — skip tests whose binaries are missing
    tasks = {}
    if "nslookup"   in run:
        if AVAILABLE_BINARIES["nslookup"]:  tasks["nslookup"]   = lambda: test_nslookup(target["host"])
        else:                               tasks["nslookup"]   = lambda: {"success": False, "error": "nslookup not available"}
    if "dig"        in run:
        if AVAILABLE_BINARIES["dig"]:       tasks["dig"]        = lambda: test_dig(target["host"])
        else:                               tasks["dig"]        = lambda: {"success": False, "error": "dig not available"}
    if "dig_trace"  in run:
        if AVAILABLE_BINARIES["dig"]:       tasks["dig_trace"]  = lambda: test_dig_trace(target["host"])
        else:                               tasks["dig_trace"]  = lambda: {"success": False, "error": "dig not available"}
    if "curl"       in run:                 tasks["curl"]       = lambda: test_curl(target["curl_url"])
    if "ports"      in run:                 tasks["ports"]      = lambda: test_ports(target["host"], ports) if ports else {}
    if "tls"        in run and (target["port"] or 443):
                                            tasks["tls"]        = lambda: test_tls(target["host"], target["port"] or 443)
    if "traceroute" in run:
        if AVAILABLE_BINARIES["traceroute"]: tasks["traceroute"] = lambda: test_traceroute(target["host"])
        else:                                tasks["traceroute"] = lambda: {"success": False, "error": "traceroute not installed — provide tools_layer_arn"}
    if "mtr"        in run:
        if AVAILABLE_BINARIES["mtr"]:        tasks["mtr"]        = lambda: test_mtr(target["host"])
        else:                                tasks["mtr"]        = lambda: {"success": False, "error": "mtr not installed — provide tools_layer_arn"}

    # Run all tasks in parallel
    t = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        futures = {ex.submit(fn): name for name, fn in tasks.items()}
        for future in concurrent.futures.as_completed(futures):
            name = futures[future]
            try:
                t[name] = future.result()
            except Exception as e:
                t[name] = {"success": False, "error": str(e)}

    destination = {
        "original":    target["original"],
        "host":        target["host"],
        "port":        target["port"],
        "scheme":      target["scheme"],
        "resolved_ip": _parse_resolved_ip(
            t.get("nslookup", {}).get("output", ""),
            t.get("dig", {}).get("output", ""),
            target["host"]
        ),
    }

    return {"source": source, "destination": destination, "tests": t}


# ---------------------------------------------------------------------------
# Fan-out
# ---------------------------------------------------------------------------

def invoke_peer(arn: str, payload: dict) -> dict:
    try:
        client = regional_client(arn)
        resp = client.invoke(
            FunctionName=arn,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload),
        )
        body = json.loads(resp["Payload"].read())
        return body
    except Exception as e:
        return {"error": str(e), "arn": arn}


# ---------------------------------------------------------------------------
# Embedded UI
# ---------------------------------------------------------------------------

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>VPC Connectivity Tester</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'IBM Plex Mono', monospace; background: #0d0d0d; color: #e0e0e0; padding: 40px 24px; max-width: 780px; margin: 0 auto; }
  h1 { font-size: 13px; color: #00ff88; letter-spacing: .15em; text-transform: uppercase; }
  p.sub { font-size: 11px; color: #555; margin-top: 6px; margin-bottom: 32px; }
  label { display: block; font-size: 10px; color: #444; letter-spacing: .2em; text-transform: uppercase; margin-bottom: 6px; }
  input[type=text], input:not([type]) { width: 100%; background: #141414; border: 1px solid #2a2a2a; color: #e0e0e0; font-family: inherit; font-size: 13px; padding: 9px 11px; outline: none; border-radius: 2px; margin-bottom: 18px; }
  input:focus { border-color: #00ff88; }
  input::placeholder { color: #3a3a3a; }
  .row { display: flex; gap: 12px; }
  .row > div { flex: 1; }
  .checks { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 20px; }
  .check-pill { display: flex; align-items: center; gap: 6px; background: #141414; border: 1px solid #2a2a2a; border-radius: 2px; padding: 5px 10px; cursor: pointer; user-select: none; font-size: 11px; color: #666; transition: border-color .15s, color .15s; }
  .check-pill input[type=checkbox] { accent-color: #00ff88; cursor: pointer; margin: 0; }
  .check-pill.active { border-color: #003320; color: #00ff88; }
  .check-pill.unavailable { opacity: .3; cursor: not-allowed; }
  .check-pill.unavailable input { pointer-events: none; }
  button.run { background: #00ff88; color: #0d0d0d; border: none; font-family: inherit; font-size: 12px; font-weight: 600; letter-spacing: .15em; text-transform: uppercase; padding: 10px 22px; cursor: pointer; border-radius: 2px; }
  button.run:disabled { opacity: .3; cursor: not-allowed; }
  hr { border: none; border-top: 1px solid #1e1e1e; margin: 28px 0; }
  pre { background: #141414; border: 1px solid #2a2a2a; padding: 14px; font-size: 12px; color: #aaa; white-space: pre-wrap; word-break: break-all; line-height: 1.7; border-radius: 2px; position: relative; }
  #copy { position: absolute; top: 8px; right: 8px; background: #1e1e1e; border: 1px solid #2a2a2a; color: #555; font-family: inherit; font-size: 10px; letter-spacing: .1em; text-transform: uppercase; padding: 3px 9px; cursor: pointer; border-radius: 2px; }
  #copy:hover { color: #00ff88; border-color: #00ff88; }
  #error { margin-top: 12px; font-size: 12px; color: #ff4455; }
  .tree { margin-top: 4px; }
  .region-block { margin-bottom: 20px; }
  .region-label { font-size: 11px; color: #888; letter-spacing: .1em; margin-bottom: 8px; }
  .region-label strong { color: #ffcc66; font-weight: 600; }
  .continent-tag { font-size: 9px; letter-spacing: .12em; text-transform: uppercase; padding: 1px 6px; border-radius: 2px; margin-left: 8px; vertical-align: middle; }
  .tag-us { background: #0d1a2e; color: #4488ff; border: 1px solid #1a3355; }
  .tag-eu { background: #1a0d2e; color: #aa66ff; border: 1px solid #331a55; }
  .vpc-block { padding-left: 16px; border-left: 1px solid #1e1e1e; margin-bottom: 8px; }
  .vpc-label { font-size: 10px; color: #555; margin-bottom: 6px; }
  .vpc-label strong { color: #888; }
  .res-name { font-size: 10px; color: #666; margin-left: 8px; }
  .res-cidr { font-size: 10px; color: #444; margin-left: 8px; font-style: italic; }
  .subnet-row { display: flex; align-items: flex-start; gap: 12px; padding: 8px 10px; border: 1px solid #1e1e1e; border-radius: 2px; margin-bottom: 6px; background: #0f0f0f; }
  .subnet-id { font-size: 11px; color: #aaa; min-width: 180px; padding-top: 2px; line-height: 1.8; }
  .subnet-status { flex: 1; font-size: 11px; line-height: 2; }
  .badge { display: inline-block; font-size: 9px; letter-spacing: .1em; text-transform: uppercase; padding: 1px 6px; border-radius: 2px; margin-right: 6px; }
  .badge-pending { background: #1a1a1a; color: #444; border: 1px solid #2a2a2a; }
  .badge-running { background: #1a1a00; color: #888800; border: 1px solid #333300; }
  .badge-ok { background: #001a0d; color: #00ff88; border: 1px solid #003320; }
  .badge-fail { background: #1a0005; color: #ff4455; border: 1px solid #330010; }
  .ok { color: #00ff88; } .fail { color: #ff4455; } .dim { color: #555; } .warn { color: #ffcc66; }
  .test-line { display: block; }
  .output-block { margin-top: 4px; background: #0a0a0a; border: 1px solid #1a1a1a; padding: 8px 10px; font-size: 10px; color: #555; white-space: pre; overflow-x: auto; line-height: 1.6; border-radius: 2px; max-height: 160px; overflow-y: auto; }
</style>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&display=swap" rel="stylesheet">
</head>
<body>
<h1>VPC Connectivity Tester</h1>
<p class="sub">DNS · HTTP · TLS · routing — across all regions and subnets</p>

<label>Target (host, IP, or full URL)</label>
<input id="target" placeholder="https://api.example.com:8080/health" oninput="updateCurl()">

<div class="row">
  <div>
    <label>Ports to scan</label>
    <input id="ports" placeholder="22, 80, 443" oninput="updateCurl()">
  </div>
</div>

<label>Tests to run</label>
<div class="checks" id="checks">
  <label class="check-pill active"><input type="checkbox" value="nslookup"   checked onchange="togglePill(this)"> nslookup</label>
  <label class="check-pill active"><input type="checkbox" value="curl"       checked onchange="togglePill(this)"> curl</label>
  <label class="check-pill active"><input type="checkbox" value="ports"      checked onchange="togglePill(this)"> ports</label>
  <label class="check-pill active"><input type="checkbox" value="tls"        checked onchange="togglePill(this)"> tls</label>
  <label class="check-pill active"><input type="checkbox" value="dig"        checked onchange="togglePill(this)"> dig</label>
  <label class="check-pill"       ><input type="checkbox" value="dig_trace"        onchange="togglePill(this)"> dig +trace</label>
  <label class="check-pill"       ><input type="checkbox" value="traceroute"       onchange="togglePill(this)"> traceroute</label>
  <label class="check-pill"       ><input type="checkbox" value="mtr"              onchange="togglePill(this)"> mtr</label>
</div>

<button class="run" id="run-btn" onclick="runTests()" disabled>Run tests</button>

<hr>

<label>AWS CLI equivalent</label>
<pre id="curl-block"><button id="copy" onclick="copyCmd()">copy</button><span id="curl-text"></span></pre>

<div id="error"></div>

<div id="topology-section" style="display:none">
  <hr>
  <label style="margin-bottom:14px;display:block">Scope</label>
  <div id="tree" class="tree"></div>
</div>

<div id="raw-section" style="display:none">
  <hr>
  <label style="margin-bottom:14px;display:block">Raw JSON output</label>
  <pre style="max-height:400px;overflow-y:auto"><button id="copy-raw" onclick="copyRaw()">copy</button><span id="raw-output"></span></pre>
</div>

<script>
  const targetEl = document.getElementById('target');
  const portsEl  = document.getElementById('ports');
  const runBtn   = document.getElementById('run-btn');
  let topology = null;
  let lastResponse = null;

  targetEl.addEventListener('input', () => { runBtn.disabled = !targetEl.value.trim(); updateCurl(); });

  function togglePill(cb) {
    cb.closest('.check-pill').classList.toggle('active', cb.checked);
    updateCurl();
  }

  function selectedTests() {
    return [...document.querySelectorAll('#checks input:checked')].map(c => c.value);
  }

  function buildPayload() {
    const ports = portsEl.value.split(',').map(p => parseInt(p.trim())).filter(p => p > 0 && p < 65536);
    return { target: targetEl.value.trim(), ports, tests: selectedTests() };
  }

  function renderRaw(data) {
    const section = document.getElementById('raw-section');
    const box = document.getElementById('raw-output');
    box.textContent = JSON.stringify(data, null, 2);
    section.style.display = 'block';
  }

  function copyRaw() {
    navigator.clipboard.writeText(document.getElementById('raw-output').textContent);
    const btn = document.getElementById('copy-raw');
    btn.textContent = 'copied';
    setTimeout(() => btn.textContent = 'copy', 1500);
  }

  function updateCurl() {
    document.getElementById('curl-text').textContent =
`aws lambda invoke \\\\
  --function-name $FUNCTION_NAME \\\\
  --payload '${JSON.stringify(buildPayload())}' \\\\
  --cli-binary-format raw-in-base64-out \\\\
  response.json && cat response.json`;
  }

  function copyCmd() {
    navigator.clipboard.writeText(document.getElementById('curl-text').textContent);
    const btn = document.getElementById('copy');
    btn.textContent = 'copied';
    setTimeout(() => btn.textContent = 'copy', 1500);
  }

  function groupTopology(results) {
    const map = {};
    for (const r of results) {
      const s = r.source || r; // support both topology (flat) and result (structured)
      if (!map[s.region]) map[s.region] = { vpcs: {} };
      const vpcs = map[s.region].vpcs;
      if (!vpcs[s.vpc_id]) vpcs[s.vpc_id] = { name: s.vpc_name||'', cidr: s.vpc_cidr||'', subnets: [] };
      vpcs[s.vpc_id].subnets.push({ id: s.subnet_id, name: s.subnet_name||'', cidr: s.subnet_cidr||'', origin_ip: s.origin_ip||'' });
    }
    return map;
  }

  function renderStatus(res) {
    if (!res) return '<span class="badge badge-pending">pending</span>';
    if (res._running) return '<span class="badge badge-running">running</span>';
    if (res.error) return `<span class="badge badge-fail">error</span> <span class="fail">${res.error}</span>`;

    const t   = res.tests || {};
    const dst = res.destination || {};
    const lines = [];
    let anyFail = false;

    if (t.nslookup !== undefined) {
      const ok = t.nslookup.success;
      if (!ok) anyFail = true;
      const rip = dst.resolved_ip ? ` <span class="res-cidr">${dst.resolved_ip}</span>` : '';
      lines.push(`<span class="test-line"><span class="dim">nslookup   </span><span class="${ok?'ok':'fail'}">${ok?'resolved':'failed'}</span>${rip}</span>`);
    }
    if (t.dig !== undefined) {
      const ok = t.dig.success;
      if (!ok) anyFail = true;
      lines.push(`<span class="test-line"><span class="dim">dig        </span><span class="${ok?'ok':'fail'}">${ok?'ok':'failed'}</span></span>`
        + (t.dig.output ? `<div class="output-block">${t.dig.output}</div>` : ''));
    }
    if (t.dig_trace !== undefined) {
      const ok = t.dig_trace.success;
      if (!ok) anyFail = true;
      lines.push(`<span class="test-line"><span class="dim">dig +trace </span><span class="${ok?'ok':'fail'}">${ok?'ok':'failed'}</span></span>`
        + (t.dig_trace.output ? `<div class="output-block">${t.dig_trace.output}</div>` : ''));
    }
    if (t.curl !== undefined) {
      const ok = t.curl.success;
      if (!ok) anyFail = true;
      lines.push(`<span class="test-line"><span class="dim">curl       </span><span class="${ok?'ok':'fail'}">${ok?'HTTP '+t.curl.status_code+' - '+t.curl.latency_ms+'ms':(t.curl.error||'failed')}</span></span>`);
    }
    if (t.tls !== undefined) {
      const ok = t.tls.success;
      if (!ok) anyFail = true;
      const warn = ok && t.tls.days_left < 30;
      const detail = ok
        ? `${t.tls.tls_version} · expires in <span class="${warn?'warn':'ok'}">${t.tls.days_left}d</span> · ${t.tls.issuer_cn}`
        : t.tls.error;
      lines.push(`<span class="test-line"><span class="dim">tls        </span><span class="${ok?'ok':'fail'}">${ok?'valid':'failed'}</span> <span class="dim">${detail}</span></span>`);
    }
    if (t.ports !== undefined) {
      const portHtml = Object.entries(t.ports).map(([p,s]) =>
        `<span class="dim">${p}/</span><span class="${s==='open'?'ok':'fail'}">${s}</span>&ensp;`
      ).join('');
      if (portHtml) lines.push(`<span class="test-line"><span class="dim">ports      </span>${portHtml}</span>`);
    }
    if (t.traceroute !== undefined) {
      const ok = t.traceroute.success;
      lines.push(`<span class="test-line"><span class="dim">traceroute </span><span class="${ok?'ok':'fail'}">${ok?'ok':'failed'}</span></span>`
        + (t.traceroute.output ? `<div class="output-block">${t.traceroute.output}</div>` : ''));
    }
    if (t.mtr !== undefined) {
      const ok = t.mtr.success;
      lines.push(`<span class="test-line"><span class="dim">mtr        </span><span class="${ok?'ok':'fail'}">${ok?'ok':'failed'}</span></span>`
        + (t.mtr.output ? `<div class="output-block">${t.mtr.output}</div>` : ''));
    }

    const badge = anyFail ? 'badge-fail' : 'badge-ok';
    return `<span class="badge ${badge}">${anyFail?'fail':'ok'}</span>` + lines.join('');
  }

  function continentTag(region) {
    if (region.startsWith("us-") || region.startsWith("ca-") || region.startsWith("sa-")) {
      return '<span class="continent-tag tag-us">us</span>';
    } else if (region.startsWith("eu-")) {
      return '<span class="continent-tag tag-eu">eu</span>';
    }
    return '';
  }

  function renderTree(grouped, resultMap) {
    const tree = document.getElementById('tree');
    tree.innerHTML = '';
    for (const [region, rdata] of Object.entries(grouped)) {
      const rb = document.createElement('div');
      rb.className = 'region-block';
      rb.innerHTML = `<div class="region-label">region &nbsp;<strong>${region}</strong>${continentTag(region)}</div>`;
      for (const [vpc_id, vdata] of Object.entries(rdata.vpcs)) {
        const vb = document.createElement('div');
        vb.className = 'vpc-block';
        const vname = vdata.name ? `<span class="res-name">${vdata.name}</span>` : '';
        const vcidr = vdata.cidr ? `<span class="res-cidr">${vdata.cidr}</span>` : '';
        vb.innerHTML = `<div class="vpc-label"><strong>${vpc_id}</strong>${vname}${vcidr}</div>`;
        for (const subnet of vdata.subnets) {
          const sr = document.createElement('div');
          sr.className = 'subnet-row';
          const sname = subnet.name ? `<span class="res-name">${subnet.name}</span>` : '';
          const scidr = subnet.cidr ? `<span class="res-cidr">${subnet.cidr}</span>` : '';
          const res = resultMap && resultMap[subnet.id];
          const originIp = subnet.origin_ip ? `<span class="res-cidr">${subnet.origin_ip}</span>` : '';
          sr.innerHTML = `<div class="subnet-id">${subnet.id}${sname}${scidr}${originIp}</div><div class="subnet-status" id="status-${subnet.id}">${renderStatus(res)}</div>`;
          vb.appendChild(sr);
        }
        rb.appendChild(vb);
      }
      tree.appendChild(rb);
    }
  }

  function updateSubnetStatus(subnet_id, res) {
    const el = document.getElementById('status-' + subnet_id);
    if (el) el.innerHTML = renderStatus(res);
  }

  function subnetIdOf(r) {
    return r.source ? r.source.subnet_id : r.subnet_id;
  }

  async function fetchTopology() {
    try {
      const res = await fetch('?topology=1');
      const data = await res.json();
      topology = data;
      document.getElementById('topology-section').style.display = 'block';
      renderTree(groupTopology(data.results), null);
      // Grey out tests whose binaries aren't available on any Lambda
      if (data.available_tools) {
        const binaryTests = { mtr: 'mtr', traceroute: 'traceroute', dig: 'dig', dig_trace: 'dig', nslookup: 'nslookup' };
        document.querySelectorAll('#checks .check-pill').forEach(pill => {
          const val = pill.querySelector('input').value;
          const binary = binaryTests[val];
          if (binary && data.available_tools[binary] === false) {
            pill.classList.add('unavailable');
            pill.classList.remove('active');
            pill.querySelector('input').checked = false;
            pill.title = `${binary} not installed — provide tools_layer_arn`;
          }
        });
      }
    } catch(e) { /* silent */ }
  }

  async function runTests() {
    document.getElementById('error').textContent = '';
    runBtn.disabled = true;
    runBtn.textContent = 'Running...';
    if (topology) {
      for (const r of topology.results) updateSubnetStatus(subnetIdOf(r), { _running: true });
    }
    try {
      const res = await fetch('', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(buildPayload()) });
      const data = await res.json();
      lastResponse = data;
      const results = data.results || [data];
      const resultMap = {};
      for (const r of results) resultMap[subnetIdOf(r)] = r;
      if (topology) {
        for (const t of topology.results) updateSubnetStatus(subnetIdOf(t), resultMap[subnetIdOf(t)] || { error: 'no response' });
      } else {
        const grouped = groupTopology(results);
        document.getElementById('topology-section').style.display = 'block';
        renderTree(grouped, resultMap);
      }
    } catch(e) {
      document.getElementById('error').textContent = 'Request failed: ' + e.message;
      if (topology) for (const r of topology.results) updateSubnetStatus(subnetIdOf(r), { error: e.message });
    } finally {
      runBtn.disabled = false;
      runBtn.textContent = 'Run tests';
      if (lastResponse) renderRaw(lastResponse);
    }
  }

  updateCurl();
  fetchTopology();
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Topology — returns region/vpc/subnet for self + all peers without running tests
# ---------------------------------------------------------------------------

def get_topology() -> dict:
    local = {**get_identity(), "available_tools": AVAILABLE_BINARIES}
    peer_arns = [a for a in os.environ.get("PEER_LAMBDA_ARNS", "").split(",") if a]
    peer_payload = {"_topology": True}

    peer_results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(len(peer_arns), 1)) as ex:
        futures = {ex.submit(invoke_peer, arn, peer_payload): arn for arn in peer_arns}
        for future in concurrent.futures.as_completed(futures):
            peer_results.append(future.result())

    return {"results": [local] + peer_results, "available_tools": AVAILABLE_BINARIES}


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------

def handler(event, context):
    # API Gateway / Lambda URL HTTP event
    http_method = (
        event.get("requestContext", {}).get("http", {}).get("method")  # Lambda URL
        or event.get("httpMethod")                                       # API Gateway v1
    )

    if http_method == "GET":
        # ?topology=1 returns region/vpc/subnet info for all peers without running tests
        qs = event.get("queryStringParameters") or {}
        if qs.get("topology"):
            return {
                "statusCode": 200,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps(get_topology()),
            }
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "text/html"},
            "body": HTML,
        }

    if http_method == "POST":
        try:
            body = json.loads(event.get("body") or "{}")
        except json.JSONDecodeError:
            return {"statusCode": 400, "body": json.dumps({"error": "invalid JSON"})}
        result = run_tests(body)
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(result),
        }

    # Direct Lambda invoke (CLI / peer)
    if event.get("_topology"):
        return get_identity()
    return run_tests(event)


def run_tests(event: dict) -> dict:
    raw_target = event.get("target")
    ports = event.get("ports", [])
    tests = event.get("tests", None)
    is_peer = event.get("_peer", False)

    if not raw_target:
        return {"error": "missing 'target' in payload"}

    target = parse_target(raw_target)
    local_result = run_local_tests(target, ports, tests)

    if is_peer:
        return local_result

    peer_arns = [a for a in os.environ.get("PEER_LAMBDA_ARNS", "").split(",") if a]
    peer_payload = {**event, "_peer": True}

    peer_results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(len(peer_arns), 1)) as ex:
        futures = {ex.submit(invoke_peer, arn, peer_payload): arn for arn in peer_arns}
        for future in concurrent.futures.as_completed(futures):
            peer_results.append(future.result())

    return {
        "target": target,
        "results": [local_result] + peer_results,
    }
