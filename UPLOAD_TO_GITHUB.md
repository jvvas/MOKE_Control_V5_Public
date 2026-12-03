# Upload to GitHub

1. Review `PRIVACY_AUDIT.md` and choose an institution-approved license.
2. On GitHub, create an empty public repository without adding a README,
   `.gitignore`, or license.
3. Open a terminal in this extracted folder and run:

```bash
git init
git add .
git commit -m "Initial public MOKE Control V5 source release"
git branch -M main
git remote add origin https://github.com/ORGANIZATION/REPOSITORY.git
git push -u origin main
```

Replace the example remote with the real repository URL. Never commit local
measurement output, calibration generated from a physical device, a device
serial, a personal access token, or a local configuration file. Use GitHub's
credential manager or browser login rather than placing credentials in files.
