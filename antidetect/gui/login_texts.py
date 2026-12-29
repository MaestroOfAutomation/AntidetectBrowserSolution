from antidetect.structures import KeyPlace, LoginChange, LoginColumn, TypedPart

LOGINS_EMPTY_TEXT = (
    'Keep a login, its password and its 2FA key together: the codes are here, and one press signs '
    'you in from any profile.'
)
LOGINS_EMPTY_HINT = (
    'Import takes pasted lines, the password file of Chrome or another manager, and the QR code of '
    'Google Authenticator.'
)
LOGINS_NO_MATCH_TEXT = 'No login matches “{search}”.'
LOGINS_NO_PASSWORD_TEXT = (
    'The logins are encrypted and open only on this computer. A recovery password opens them on '
    'another one too.'
)
LOGINS_FILE_KEY_TEXT = (
    'This computer has no keychain, so the key lies in a file next to the logins: whoever copies '
    'the data folder can read them.'
)
LOGINS_PLACE_TITLES: dict[KeyPlace, str] = {
    KeyPlace.KEYCHAIN: 'The logins are encrypted, their key is in the Keychain of this Mac.',
    KeyPlace.DPAPI: 'The logins are encrypted, their key is tied to your Windows user.',
    KeyPlace.SECRET_SERVICE: 'The logins are encrypted, their key is in the keyring of this user.',
    KeyPlace.FILE: LOGINS_FILE_KEY_TEXT,
}
LOGINS_CLOCK_TEXT = (
    'The clock of this computer is {count} minutes off, so sites refuse the codes. Turn on the '
    'automatic time in the settings of the system.'
)
CLOCK_LIMIT_S = 25.0

PASSKEYS_TITLE = 'Passkeys in all profiles'
PASSKEYS_TEXT = 'Create a passkey on a site once and sign in with it from any profile.'
# 'conditionalGet' of PublicKeyCredential.getClientCapabilities() is false with the extension.
PASSKEYS_OFF_TEXT = (
    'It is off: with it sites can notice that this browser keeps passkeys in its own way. Some of '
    'them also offer to create a passkey right after a sign-in.'
)
PASSKEYS_TRACE_TEXT = (
    'Sites can notice that this browser keeps passkeys in its own way. Some of them also offer to '
    'create a passkey right after a sign-in.'
)
PASSKEYS_CHROME_OFF_TEXT = (
    'It is off in Google Chrome and Chromium: there sites can notice that the browser keeps '
    'passkeys in its own way.'
)
PASSKEYS_CHROME_ON_TEXT = (
    'It is on in Google Chrome and Chromium too: there sites can notice that the browser keeps '
    'passkeys in its own way.'
)

SAVED_PASSWORDS_TITLE = 'Passwords that you save in ABS'
SAVED_PASSWORDS_TEXT = (
    'Press “Save” when ABS offers to save a password, and the login appears here, only for its '
    'profile. Sites do not see this.'
)

RECOVERY_TEXT = (
    'It opens the logins on another computer, or here after the system is installed again. Nobody '
    'can bring it back: write it down.'
)
UNLOCK_TEXT = 'Everything is here. Type the recovery password once on this computer.'
CLOSED_TITLE = 'The logins are closed'
DAMAGED_TITLE = 'The file with the logins is damaged'
CLOSED_COPY_TEXT = 'The app keeps a copy of each day when they changed.'
START_ANEW_TEXT = (
    'The page starts empty. The closed file stays among the copies, so it opens if its key comes '
    'back.'
)
NO_COPIES_TEXT = 'There are no copies yet: the app makes one before the first change of a day.'
RESTORE_TEXT = (
    'Passwords and 2FA keys become as they were then. Logins and passkeys that were added later '
    'stay. What is here now becomes a copy too.'
)
COPY_SAME_TEXT = 'Nothing has changed: this copy has the same logins as here.'
COPY_CLOSED_TEXT = 'does not open on this computer'

EXPORT_VAULT_TEXT = (
    'All logins go into one file: passwords, 2FA keys, backup codes and passkeys. It opens with '
    'the password that you give it here.'
)

IMPORT_LINES_TEXT = (
    'Paste one login per line: site, login, password, 2FA key. Another order is fine too, the next '
    'step asks about it.'
)
IMPORT_LINES_PLACEHOLDER = 'shop.example, ann@mail.example, password, 2FA key'
IMPORT_FILES_HINT = (
    'Or a file: a table, passwords of Chrome, Firefox or a password manager, a picture with a QR '
    'code of Google Authenticator, logins of this app.'
)
IMPORT_PARTS_TEXT = (
    'This is code {number} of {count}: Google Authenticator shows the others one after another. '
    'Import each of them.'
)
IMPORT_LEFT_TEXT = (
    'Left out: {count} keys whose codes count presses instead of time, or of a rare kind.'
)
IMPORT_NOTHING_ERROR = 'There is no login in it.'
IMPORT_PROFILES_ERROR = (
    'This file has profiles with their logins: import it on the page Settings.'
)
CHANGE_TITLES: dict[LoginChange, str] = {
    LoginChange.NEW: 'new',
    LoginChange.CHANGED: 'changes the one here',
    LoginChange.SAME: 'here already',
}
LOGIN_COLUMN_TITLES: dict[LoginColumn, str] = {
    LoginColumn.SITE: 'Site',
    LoginColumn.LOGIN: 'Login',
    LoginColumn.PASSWORD: 'Password',
    LoginColumn.TWO_FACTOR: '2FA key',
    LoginColumn.BACKUP_CODES: 'Backup codes',
    LoginColumn.NOTE: 'Note',
}
LOGIN_FILE_SIZE_LIMIT = 20_000_000
# An image of the clipboard goes the way of a file that `<input type="file">` has taken.
PICTURE_PASTE_HANDLER = """(event) => {
  const file = [...event.clipboardData.files].find((item) => item.type.startsWith('image/'));
  if (!file) return;
  event.preventDefault();
  getElement(UPLOAD_ID).$refs.qRef.addFiles([file]);
}"""

LOGIN_VALUE_PART_TITLES: dict[TypedPart, str] = {
    TypedPart.LOGIN: 'Login',
    TypedPart.PASSWORD: 'Password',
}
LOGIN_VALUE_HINT = 'The task gets only this login. The AI does not see the password.'
LOGIN_VALUE_CODE_HINT = (
    'The app makes the code when it is typed. The AI sees neither the code nor the key.'
)
LOGIN_VALUE_MANY_HINT = 'Each profile takes the login that it has used, else the next free one.'
LOGIN_VALUE_FEW_TEXT = (
    '{login_count} logins for {run_count} profiles: choose one for each, or a single one for all.'
)

ERASE_LOGIN_TEXT = (
    'Its password, 2FA key, backup codes and passkeys are deleted from this computer, also from '
    'the copies of the logins. There is no undo.'
)
ERASE_PASSKEY_TEXT = (
    'The passkey is deleted from this computer, also from the copies of the logins. There is no '
    'undo. Remove it in the settings of the site too.'
)
ERASE_ALL_TEXT = (
    'Profiles with their cookies and wallets and logins with their passkeys are deleted from this '
    'computer, also from the copies of the logins. There is no undo.'
)
CLOSED_COPIES_TEXT = (
    'Deleted. {count} old copies of the logins do not open on this computer, so it can still be in '
    'them.'
)
# Trap: WKWebView of the app window writes to the clipboard only inside a click. The promise of a
# `ClipboardItem` can come later, the code itself comes from the app.
CODE_SCRIPT = """
<script>
document.addEventListener('click', (event) => {
  const source = event.target.closest('[data-code-of], [data-code-login]');
  if (!source) return;
  const canCopy = window.isSecureContext && Boolean(navigator.clipboard?.write);
  const answer = new Promise((resolve) => { window.codeAnswer = {resolve}; });
  emitEvent('copy_code', {
    profile_id: source.dataset.codeOf ?? '',
    login_id: source.dataset.codeLogin ?? '',
    can_copy: canCopy,
  });
  if (!canCopy) return;
  const text = answer.then(([code]) => new Blob([code], {type: 'text/plain'}));
  const written = navigator.clipboard.write([new ClipboardItem({'text/plain': text})]);
  Promise.all([answer, written]).then(
    ([[, note]]) => emitEvent('clipboard', {ok: true, note}),
    () => emitEvent('clipboard', {ok: false}),
  );
}, true);
</script>
"""
LINK_WARNING_TEXT = (
    'Another profile uses this account already. After the sign-in the site knows that both are '
    'yours.'
)
LIMIT_HINT = 'Empty: every profile can use it.'
ADDRESS_HINT = 'Only when the login form is not on the first page of the site.'
BACKUP_CODES_HINT = 'One per line. The card of the login remembers the used ones.'
TYPED_PART_TITLES: dict[TypedPart, str] = {
    TypedPart.LOGIN: 'login',
    TypedPart.PASSWORD: 'password',
    TypedPart.CODE: '2FA code',
}
SIGN_IN_WAIT_TEXT = 'The profile types it now. Leave its window alone for a moment.'
SIGN_IN_DONE_TEXT = 'Typed at {site}: {parts}.'
SIGN_IN_REFUSED_TEXTS: dict[TypedPart, str] = {
    TypedPart.LOGIN: 'The site still asks for the login. Check it.',
    TypedPart.PASSWORD: 'The site still asks for the password. Check it.',
    TypedPart.CODE: 'The site still asks for the 2FA code. Check its key.',
}
SIGN_IN_NOTHING_TEXT = (
    'Nothing typed: {site} shows no field for it. Open its login form in the profile and press '
    'Sign in again.'
)
SIGN_IN_PASSKEY_TEXT = (
    'This login has only a passkey: press the button for passkeys on the site and pick the account.'
)
