## Mac Installation Instructions
Telltale Analysis runs on macOS 15 (Sequoia) or newer, on Apple silicon and Intel Macs.

1. Go to the [releases](https://github.com/afewsmallchanges/telltale-analysis/releases) page and open the desired release (usually the latest).
2. Download the `.dmg` for your Mac:
   - **`macOS-AppleSilicon`** for Macs with an M1, M2, M3 or newer chip
   - **`macOS-Intel`** for older Macs with an Intel processor

   Not sure? Apple menu → About This Mac: the **Chip** line says Apple M…, the **Processor** line says Intel.
3. Open the `.dmg` and drag **Telltale Analysis** onto **Applications**.

### Opening it the first time
The app isn't signed with an Apple Developer ID yet, so macOS asks you to allow it once:

1. Open **Telltale Analysis** from Applications. macOS says it can't verify it: click **Done**.
2. Open **System Settings → Privacy & Security**, scroll down to **Security**, and click **Open Anyway** next to Telltale Analysis (this button shows for about an hour after step 1).
3. Click **Open Anyway** again and enter your password.

From then on it opens normally.

If macOS instead says the app **"is damaged and can't be opened"**, open Terminal and run:

```
xattr -dr com.apple.quarantine "/Applications/Telltale Analysis.app"
```

then open it again.

### Where your data is kept
Imported clips, boards and projects are stored in `~/Library/Application Support/telltale` (Help → Open data folder).
