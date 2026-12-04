# Signing and notarizing PrinterLink.app

A downloaded app opens without warnings only if it is signed with a **Developer ID Application** certificate and
notarized by Apple. One-time setup (needs the paid Apple Developer Program, and the Account Holder role to create
the certificate):

1. **Membership.** At <https://developer.apple.com/account>, check that the membership is active and note the
   **Team ID** (10 characters, under Membership details).
2. **Certificate.** In Xcode: Settings → Accounts → select your Apple Account → your team → **Manage Certificates…**
   → **+** → **Developer ID Application**. Check it with
   `security find-identity -v -p codesigning` (a line starting `Developer ID Application:` appears).
3. **App-specific password.** At <https://account.apple.com> → Sign-In and Security → App-Specific Passwords,
   create one named `printerlink-notary`.
4. **Notary profile** (stored in your keychain; you type the password, it isn't saved anywhere else):
   ```bash
   xcrun notarytool store-credentials printerlink-notary --apple-id YOUR_APPLE_ID_EMAIL --team-id YOUR_TEAM_ID
   ```

Then build, sign, notarize and staple:

```bash
OUT=~/Library/Caches/PrinterLink-build macos/build-app.sh --release
```

It signs every binary inside out with the hardened runtime, submits the app and then the disk image to Apple,
staples the tickets, and checks the result with `spctl`. Output: `build/PrinterLink-<version>.dmg`.
