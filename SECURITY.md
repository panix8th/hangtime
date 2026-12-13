# Security policy

## Supported versions

Security fixes go into the latest release only.

## Reporting a vulnerability

Please don't open a public issue for security problems. Report them privately through GitHub: open the repository's **Security** tab (called **Security and quality** on some accounts) and choose **Report a vulnerability**. You'll get an answer within 7 days.

## Scope

Hangtime opens 3MF files, which are ZIP archives that can come from anywhere. Problems worth reporting include:

- a crafted 3MF that writes files outside Hangtime's job folder, or overwrites files it shouldn't
- a crafted 3MF that makes Hangtime use excessive memory or disk space
- a way to make Hangtime run a program other than the configured `bambu-studio.exe`

Hangtime makes no network connections. Problems inside Bambu Studio itself should go to [Bambu Lab](https://github.com/bambulab/BambuStudio).
