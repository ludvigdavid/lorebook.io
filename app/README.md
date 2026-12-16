# Lorebook for iPhone

An Expo app that runs Lorebook full screen. It loads the hosted site
(https://ludvigdavid.github.io/lorebook.io/), so every website update reaches the app at once.

What the app adds on top of the website:

- full screen, no Safari bars; the notch and bottom areas take the page's colours
- saving files (Send to phone, backups, wiki exports) opens the iPhone share sheet: Save to Files, AirDrop, Mail
- links to other sites (Wiktionary, Wikipedia) open in Safari
- Google sign-in: opens in Safari (Google blocks sign-in inside apps' web views) and comes back signed in

## Try it on your phone with Expo Go

On your PC, in this folder:

```
npm install
npx expo start
```

Scan the QR code with the iPhone camera; it opens in Expo Go. Phone and PC must be on the same Wi-Fi.
If they can't find each other, use `npx expo start --tunnel`.

## Not done yet

- AI from the phone: the Claude bridge listens only on the PC itself, so the phone can't reach it yet.
- Offline start: the app needs the internet to open, because it loads the website.
- App icon and splash screen.
- App Store build (EAS) and submission.
