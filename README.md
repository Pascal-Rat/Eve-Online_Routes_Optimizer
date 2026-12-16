# EVE Online Courier Route Optimizer

Find the highest-paying mix of public courier contracts your ship can carry in the time you have.
The planner runs locally with public ESI data and a bundled map. No EVE login required.

![A one-hour Jita loop with three contracts, 45 jumps and 25.65M ISK in rewards](docs/assets/ui-planner.png)

## Run locally

Install **Python 3.12** on **Linux x64** or **Windows x64**. Open the latest successful
[main build](https://github.com/Pascal-Rat/Eve-Online_Routes_Optimizer/actions/workflows/ci.yml?query=branch%3Amain),
download the artifact for your OS and unzip it. Open a terminal in the folder containing the `.whl` file.

**Linux**

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install ./*.whl
.venv/bin/eve-courier web
```

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install (Get-Item .\*.whl).FullName
.\.venv\Scripts\eve-courier.exe web
```

The planner opens at [127.0.0.1:8765](http://127.0.0.1:8765/). Keep the terminal open.
Next time, run just the last command. See the [source build instructions](docs/BENCHMARKS.md) for development.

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

The tracker cannot accept or cancel contracts in EVE. Restarting restores the applied route
and accepted jobs. Run **Find route** or **Refresh & replan** again for an unapplied preview.
For older trip files, replan once before accepting new **At pickup** jobs.

[How the solver works](docs/HOW_THE_SOLVER_WORKS.md) · [CLI and benchmarks](docs/BENCHMARKS.md) ·
[Storage and security](SECURITY.md)

Independent beta project. EVE Online belongs to CCP Games.
[MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
