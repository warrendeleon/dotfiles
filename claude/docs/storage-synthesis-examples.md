# How a 2,199-word technical article became 1,592 words

The Supabase Storage comparison draft kept 14 examples. Its 33 claims were a checklist. The reader needed to decide whether to send a photo again. These excerpts show the editing choices, not a model outline or a guarantee of accuracy.

## Bring distant facts together

The introduction announced the series. The retry loop explained overwriting. A later warning repeated the header and the upload method supplied the filename. A lost response connects all four passages. The revision opens with the consequence and puts the warning beside the action.

> A photo upload can time out after Supabase has stored the file. The app has no way to tell whether the upload succeeded. **Retry with the same path and bytes** and set `x-upsert: true` so the second request can overwrite the first upload.

> Tapping Upload again starts a new `uploadProfilePicture` call. Each call uses `Date.now()` to build `${userId}/profile-${timestamp}.jpg`. Different milliseconds produce separate files, so a manual retry can leave the first file orphaned.

The full draft keeps the same-millisecond collision here too. The series links move to setup. The reader can now distinguish two actions that the word “retry” hides.

## Repair by replacing the claim

“Delete is a single DELETE request” missed what the authentication layer could do. A long qualification after that sentence would leave the misleading claim in place.

> Delete allows token replay but has no backoff. The caller handles transient failures.

The first sentence separates the mechanisms. The second tells the reader who acts next.

## Keep the reason a human needs

The code already shows the order of operations. The explanation is worth keeping because it tells readers why the order matters and what the check cannot prove.

> Checking `SecureStore.get(SecureStoreKey.ACCESS_TOKEN)` first saves reading the file when the user is signed out. An expired token still reaches the server.

For a new subject, find its own decision. Combine evidence where it changes that decision and test the shortest explanation against the strongest exception.
