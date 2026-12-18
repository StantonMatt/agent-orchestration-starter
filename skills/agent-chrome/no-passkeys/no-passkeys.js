// Agents can't use passkeys (they live on the user's phone), and Chrome's own
// passkey window blocks the page, so "Try another way" can't be clicked.
// Refuse passkey requests at once, as a cancel would, so sites offer their
// other methods. Loaded by agent-chrome's Playwright MCP (--init-script) and,
// as an unpacked extension, in the "Agent Use" Chrome profile Terra drives.
(() => {
  const credentials = navigator.credentials;
  if (!credentials) return;
  for (const name of ['get', 'create']) {
    const original = credentials[name];
    credentials[name] = function (options) {
      if (options?.publicKey) return Promise.reject(new DOMException('Passkeys are off for agents.', 'NotAllowedError'));
      return original.apply(this, arguments);
    };
  }
  const pkc = globalThis.PublicKeyCredential;
  if (pkc) for (const name of ['isConditionalMediationAvailable', 'isUserVerifyingPlatformAuthenticatorAvailable'])
    if (pkc[name]) pkc[name] = async () => false;
})();
