"""Run from the SeatLock V3 folder with python seatlock_load.py."""
import os
import sys
import time
import uuid
import random
import json
from pathlib import Path

if __name__ != "__main__":
    from locust import HttpUser, task, between, events
    base = os.environ["SEATLOCK_TEST_URL"]
    if not base.startswith("http://127.0.0.1:") or not base.split(":")[-1].isdigit():
        raise ValueError("Expected local test container")
    outcomes = {}

    @events.quitting.add_listener
    def save_counts(environment, **kwargs):
        Path(os.environ["OUTCOMES"]).write_text(json.dumps(outcomes))

    class Buyer(HttpUser):
        host = base
        wait_time = between(1, 2)

        def on_start(self):
            if self.client.base_url != base:
                raise ValueError("Use the isolated test stack only")
            self.auth = None

        @task
        def checkout(self):
            if not self.auth:
                r = self.client.post("/session", timeout=10)
                if r.status_code != 200:
                    return
                self.auth = {"Authorization":"Bearer "+r.json()["token"]}
            event = random.randrange(3)
            r = self.client.get("/inventory?event="+str(event),name="/inventory",timeout=10)
            if r.status_code != 200:
                return
            seat = random.randint(1, 6)
            headers = {**self.auth,"Idempotency-Key":uuid.uuid4().hex}
            with self.client.post(f"/holds?event={event}&seat={seat}",headers=headers,
                                  name="/holds",catch_response=True,timeout=10) as response:
                code = str(response.status_code)
                outcomes[code] = outcomes.get(code,0)+1
                if response.status_code == 409 and response.json().get("detail")=="Seat taken. Pick another.":
                    response.success()
                    return
                if response.status_code != 200:
                    response.failure("Unexpected hold result "+code)
                    return
                token = response.json()["id"]
            self.client.post("/tickets/"+token+"/cancel",headers=self.auth,
                             name="/tickets/{id}/cancel",timeout=10)
else:
    import argparse, csv, shutil, tempfile, subprocess, secrets
    from concurrent.futures import ThreadPoolExecutor
    from urllib.request import Request, build_opener, ProxyHandler
    from urllib.error import HTTPError

    def race(url):
        def request(path,headers=None):
            req=Request(url+path,data=b"",headers=headers or {})
            try:
                with build_opener(ProxyHandler({})).open(req,timeout=20) as r:
                    return r.status,json.load(r)
            except HTTPError as exc:
                return exc.code,json.load(exc)
        def attempt(i):
            status,body=request("/session")
            if status!=200:
                raise RuntimeError("Guest session failed: "+str(status))
            return request("/holds?event=0&seat=24",{"Authorization":"Bearer "+body["token"],
                          "Idempotency-Key":uuid.uuid4().hex})[0]
        with ThreadPoolExecutor(20) as pool:
            codes=list(pool.map(attempt,range(20)))
        return codes.count(200),codes.count(409)

    def main():
        parser=argparse.ArgumentParser()
        parser.add_argument("--users",type=int,choices=[10,50,100,200],default=10)
        n=parser.parse_args().users
        source=Path.cwd()
        script=Path(__file__).resolve()
        if subprocess.run([sys.executable,"-m","locust","--version"]).returncode:
            sys.exit("Run python -m pip install locust")
        report=source/"load-results"/(time.strftime("%Y%m%d-%H%M%S")+"-"+str(n))
        report.mkdir(parents=True)
        env={**os.environ,"V3_JWT_SECRET":secrets.token_hex(32),"V3_ADMIN_KEY":secrets.token_hex(32)}
        project="slbench"+secrets.token_hex(5)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for file in ["app.py","worker.py","index.html","demo.py","requirements.txt","Dockerfile"]:
                shutil.copyfile(source/file,root/file)
            config=(source/"compose.yaml").read_text(encoding="utf-8-sig")
            if '127.0.0.1:8003:8000' not in config or 'data:/var/lib/postgresql/data' not in config or 'external:' in config:
                sys.exit("Expected the original V3 compose.yaml. Stopping.")
            (root/"compose.yaml").write_text(config.replace("127.0.0.1:8003:8000","127.0.0.1::8000").replace("name: seatlock-v3","name: "+project))
            def compose(*args,capture=False):
                return subprocess.run(["docker","compose","-f","compose.yaml","-p",project,*args],
                    cwd=root,env=env,check=True,text=True,stdout=subprocess.PIPE if capture else None).stdout
            def sql(query):
                return compose("exec","-T","db","psql","-U","seat","-d","seat","-Atc",query,capture=True).strip()
            try:
                compose("up","--build","-d")
                endpoint=compose("port","web","8000",capture=True).strip()
                if not endpoint.startswith("127.0.0.1:") or not endpoint.split(":")[-1].isdigit():
                    raise RuntimeError("Unexpected test port")
                url="http://"+endpoint
                for i in range(60):
                    try:
                        with build_opener(ProxyHandler({})).open(url+"/inventory",timeout=3) as response:
                            if len(json.load(response)["seats"])==24:
                                break
                    except OSError:
                        pass
                    time.sleep(1)
                else:
                    compose("logs","--tail=15","web")
                    raise RuntimeError("Test server unavailable")
                wins,conflicts=race(url)
                active=sql("SELECT count(*) FROM tickets WHERE ev=0 AND seat=24 AND state IN ('held','confirmed')")
                race_line=f"20 guest attempts: {wins} holds, {conflicts} conflicts, {active} live rows"
                print(race_line,flush=True)
                if (wins,conflicts,active)!=(1,19,"1"):
                    raise RuntimeError("Race check failed")
                # At most 100 more sessions in the first minute after the race.
                rate=1 if n>100 else 5
                seconds=245 if n>100 else 60
                result=subprocess.run([sys.executable,"-m","locust","-f",str(script),"--headless",
                    "-u",str(n),"-r",str(rate),"-t",str(seconds)+"s","--stop-timeout","15",
                    "--csv","run","--html","report.html","--only-summary"],cwd=report,
                    env={**env,"SEATLOCK_TEST_URL":url,"OUTCOMES":str(report/"holds.json"),"NO_PROXY":"127.0.0.1"})
                duplicate=sql("SELECT count(*) FROM (SELECT ev,seat FROM tickets WHERE state IN ('held','confirmed') GROUP BY ev,seat HAVING count(*)>1) AS d")
                with (report/"run_stats.csv").open(encoding="utf-8-sig") as f:
                    row=next(x for x in csv.DictReader(f) if x["Name"]=="Aggregated")
                summary=[race_line,f"Target: {n} users, ramp {rate}/s, {seconds}s including ramp",
                    "Hold HTTP codes: "+(report/"holds.json").read_text(),
                    "Duplicate active seat groups at end: "+duplicate]
                for key in ["Request Count","Failure Count","Requests/s","Average Response Time","95%","99%"]:
                    summary.append(key+": "+str(row.get(key,"see CSV")))
                summary.append("Latency in ms. Expected seat conflicts count as successful HTTP interactions.")
                print("\n".join(summary),report,sep="\n")
                (report/"summary.txt").write_text("\n".join(summary))
                if result.returncode or duplicate!="0" or not int(row["Request Count"]):
                    sys.exit("Inspect report.html before using these results.")
            finally:
                compose("down","-v")
    main()
