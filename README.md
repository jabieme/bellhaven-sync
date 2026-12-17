# Bellhaven CRM Reviewer

A local review queue for comparing the Bellhaven community directory with CRM accounts. The application collects website details, matches accounts and presents proposed changes with supporting evidence. It runs on Python 3.11 or later without third-party Python packages or AI services.

**This build connects to the live CRM.** A fresh download starts empty. Scraping and matching only read from the CRM. Choosing **Yes, send to CRM** on a confirmation screen can change real account records.

## First run on Windows

1. Download and extract the entire repository into a writable folder. Install Python 3.11 or newer with the Python launcher or Python on PATH. The default HTTPS client on Windows is the system curl.exe.
2. Double-click **Review.cmd**. Enter your CRM API key when prompted. The Bellhaven parent account ID is preconfigured for interview purposes only. A production version would automatically discover it through the CRM API.
3. Choose whether to remember the API key. The default keeps it for this session. Saving it uses Windows encryption for the current user.
4. Keep the terminal open and visit [the local reviewer](http://127.0.0.1:8787/).
5. Select **Re-scrape website**. Allow about two minutes for the first collection. The queue refreshes while the job runs. Ordinary browser refreshes and subsequent launches reuse saved results.

For a read-only walkthrough, run `python Bellhaven.pyz init` first, then set `writes_enabled = false` in the private `var/config.toml` before starting the launcher. Restart after any settings change. Stop the app with Ctrl+C.

## Reviewing proposals

| Action | Effect |
| --- | --- |
| Review | Shows the directory evidence and current CRM values. |
| Approve | Opens confirmation and reads the account again. |
| Yes, send to CRM | Rechecks the account and billing rules before submitting the approved fields. |
| Cancel | Leaves the proposal pending. |
| Reject | Records a local decision without a CRM write. |
| Mark reviewed | Acknowledges an evidence-only issue locally. |
| History | Shows earlier decisions, before-and-after values and eligible items to reopen. |

Addresses and ZIP codes take priority within a city and state. Name matching uses a 0.90 threshold and a 0.15 lead for a unique high-confidence result. Phones provide supporting evidence. Check ambiguous matches before creating an account.

If both lifetime revenue and outstanding receivables are positive, an ownership change creates a new account and links the old one. A **Partial** result needs review. Verify the existing records before finishing the link. A rescrape can surface dependent proposals, including duplicates after a parent correction.

## Private data and credentials

The default local data folder is `var/`. To use a different private folder set `BELLHAVEN_DATA_DIR` to its absolute path before launching. On Windows a saved `crm.dpapi` takes precedence over `BELLHAVEN_CRM_TOKEN`. Without a saved key the launcher accepts that environment variable or prompts for a key.

The interview parent ID is the only CRM identifier included. Keep all other account identifiers, credentials, local configuration, captures, databases, history exports and backups out of Git. Edit only the private settings file. Never put the API key in a browser URL, commit, issue or screenshot.

## Running from a terminal

Run these commands from the repository root. Use `py -3` in place of `python` if needed.

| Command | Purpose |
| --- | --- |
| `python launch.py` | First-time setup and local reviewer |
| `python Bellhaven.pyz init` | Create missing private settings without network access |
| `python Bellhaven.pyz check` | Check local configuration and credential format offline |
| `python Bellhaven.pyz run --scope full --preview` | Fetch directory and CRM data, report proposed changes and leave the queue unchanged |
| `python Bellhaven.pyz run --scope full` | Refresh the local queue |
| `python Bellhaven.pyz serve` | Open the local server with existing settings |

## Optional daily scheduling

**Both options are off by default. Choose one.** Opening the reviewer does not register a Windows task, and GitHub ignores `daily.yml` while it stays in the repository root.

Both options target **6:15 AM New York time** and allow 30 minutes per run. The reviewer can stay closed. A full run refreshes the public directory, reads the CRM, matches accounts and updates the local queue. Scheduled runs never approve proposals or write to the CRM. Open the reviewer afterward to inspect the results.

- **Full** is the daily default. **Match** skips the website and uses the last complete directory. Run full successfully before using match.
- **Preview** fetches data and saves a report without updating the queue. To try it before enabling a schedule, run `python Bellhaven.pyz run --scope full --preview` with your credentials available.
- Use the **same private data folder** for the scheduler and reviewer. Reports are under `LIVE/directory/reports/` inside that folder. If a run succeeds but the queue looks empty, check the folder and preview setting first.

### Option 1 — Windows Task Scheduler

Use this option for a single Windows workstation. The supplied script requires the Windows time zone ID `Eastern Standard Time`. It stops if the machine uses another time zone. Keep the extracted folder in a permanent location.

1. Run **Review.cmd** once under the Windows account that will run the task. Choose **Y** to remember your encrypted key, or make `BELLHAVEN_CRM_TOKEN` available to that account outside the terminal session. A key entered for one session cannot be reused by the scheduled task.
2. Open PowerShell in the repository root. Run the following commands to locate Python 3.11 or newer, check the private settings offline and register the daily task. If you use the Python launcher, replace `python` in the first line with `py -3`.

   ```powershell
   $python = python -c "import sys; print(sys.executable)"
   & $python Bellhaven.pyz check
   if ($LASTEXITCODE -ne 0) { throw 'Complete setup before scheduling.' }
   .\schedule.ps1 -Python $python -Scope full
   Get-ScheduledTaskInfo -TaskName 'Bellhaven daily review'
   ```

3. Confirm **NextRunTime**. For an immediate full run, open **Task Scheduler → Task Scheduler Library → Bellhaven daily review → Run**. After it finishes, check **Last Run Result** for `0x0` and open the latest report. Keep the computer on and the task account signed in for scheduled runs.

**Pause or resume** by choosing **Disable** or **Enable** on the task. Choose **Delete** to remove the schedule. If you move the application or Python, remove the old task and register it again.

### Option 2 — GitHub Actions

Use this option for a trusted private repository and a self-hosted Windows runner. The queue stays on the runner's computer. GitHub receives a run summary. Keep the runner online and limit who can change the workflow or run code on that machine.

1. In the repository, open **Settings → Actions → Runners → New self-hosted runner**. Choose Windows and follow [GitHub's runner setup instructions](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/add-runners). Confirm the runner is online and has the `self-hosted` and `Windows` labels. Its account needs Python 3.11+ as `python`, PowerShell 7 as `pwsh`, and Windows curl.
2. Under **Settings → Secrets and variables → Actions**, add a repository **variable** named `BELLHAVEN_DATA_DIR` with an absolute private path outside the runner checkout, such as `C:\BellhavenData`. Give the runner account access. Add `BELLHAVEN_CRM_TOKEN` as a repository **secret**. A saved Windows key takes precedence and must belong to the runner account. For a separate service account, use a folder without another user's `crm.dpapi`.
3. On the same workstation, point the reviewer at that folder. For example, in PowerShell run `$env:BELLHAVEN_DATA_DIR = 'C:\BellhavenData'` and then `.\Review.cmd` in that session. To keep using the same folder after restart, set the variable in your Windows user environment.
4. Ensure Actions is enabled, then **copy** the root `daily.yml` to `.github/workflows/daily.yml`. Keep the original for the application build. Commit and push the copy to the default branch. This activates the [daily schedule](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule). The workflow expects `Bellhaven.pyz` at the repository root.
5. To [run the workflow manually](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow), open **Actions → Bellhaven daily review → Run workflow**. Select the default branch and `full`, leave **preview** checked, and run it. Check the run summary. Uncheck **preview** on a second manual run to populate the queue immediately. Scheduled runs use the default branch and run in full mode with preview off.

**Pause or resume** under **Actions → Bellhaven daily review** using **Disable workflow** or **Enable workflow**. To remove the schedule permanently, delete the workflow copy from `.github/workflows/` and push that change.

## Development

The source files and prebuilt Python zip application are included. Run `python -B build.py` after source edits, then `python -B -m unittest -v test_offline` for offline checks. Commit the rebuilt `Bellhaven.pyz` with its source. The build uses an explicit file list. The ZIP application can also be used alone with the terminal commands after initialization and private configuration.
