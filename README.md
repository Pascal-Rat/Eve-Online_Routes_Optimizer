# EVE Online Courier Route Optimizer

Find the highest-paying mix of public courier contracts your ship can carry in the time you have.
The planner runs locally with public ESI data and a bundled map. No EVE login required.

![A one-hour Jita loop with three contracts, 45 jumps and 25.65M ISK in rewards](docs/assets/ui-planner.png)

## Run locally

[Download the source](https://github.com/Pascal-Rat/Eve-Online_Routes_Optimizer/archive/refs/heads/main.zip),
extract it and open a terminal in the project folder. Use **Python 3.12 or newer**.

**Linux or macOS**

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/eve-courier web
```

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\eve-courier.exe web
```

The planner opens at [127.0.0.1:8765](http://127.0.0.1:8765/). Keep the terminal open.
Next time, run just the last command.

## Plan a haul

1. Set your start system, free cargo space, collateral and flight time. **Highsec** applies to every jump.
   Turn off **Return to start** to finish elsewhere.
2. **Scan contracts** between NPC stations. Rescan after changing regions or enabling zKill reports.
   The planner uses ordinary stargates. Reports can miss camps.
3. **Find route** maximizes total gross ISK. Expand a stop to check the gates and parcel.
   **Compare jobs** ranks individual hauls by ISK per hour.
4. Verify the IDs, rewards, collateral and deadlines in EVE. With **Before flight**, accept every
   selected contract up front. With **At pickup**, reuse collateral after deliveries and check
   each listing on arrival. It may have disappeared.
5. **Start trip** and record each pickup and delivery after doing it in EVE.
   **Refresh & replan** keeps accepted jobs. Review new work before choosing **Apply new route**.

The tracker cannot accept or cancel contracts in EVE. After restarting the server, solve or
replan again to start a saved preview. Accepted jobs stay on file.

[How the solver works](docs/HOW_THE_SOLVER_WORKS.md) · [CLI and benchmarks](docs/BENCHMARKS.md) ·
[Storage and security](SECURITY.md)

Independent beta project. EVE Online belongs to CCP Games.
[MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
