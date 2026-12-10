# blauertee

[![QR code for adding this repo to F-Droid](https://blauertee.github.io/fdroid/qr.svg)](https://blauertee.github.io/fdroid/repo?fingerprint=D74A8662CF08D9C75371D8B030730DF825E1F759636F85198D32A8214E9B35EE)

```
https://blauertee.github.io/fdroid/repo?fingerprint=D74A8662CF08D9C75371D8B030730DF825E1F759636F85198D32A8214E9B35EE
```

## About this repo

Placeholder description for this F-Droid repository.

## Stable and nightly versions

`sources/<app id>.yml` points at an app's newest build. If
`sources/stable/<app id>.yml` exists too, its build is what F-Droid offers by
default, and newer ones only go to people who turn on *Allow beta updates* in
the app's menu in F-Droid. Without it, everyone gets the newest build.

Both files are written by the app's release workflow. A stable one can carry a
`changelog`, which F-Droid shows as "What's new".
