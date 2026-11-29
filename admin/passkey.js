const instructions = document.querySelector('#instructions');
const registration = document.querySelector('#registration');
const code = document.querySelector('#code');
const login = document.querySelector('#login');
const statusText = document.querySelector('#status');
const back = document.querySelector('#back');

async function request(path, data) {
  const response = await fetch('/auth/' + path, data === undefined ? {} : {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '認証に失敗しました。');
  return result;
}

async function showStage() {
  const {stage, authenticated} = await request('status');
  registration.hidden = stage === 'active';
  login.hidden = stage === 'setup' || authenticated;
  back.hidden = stage === 'active' && !authenticated;
  instructions.textContent = {
    setup: '設定コードを入力し、パスキーの保存先に1Passwordを選んでください。',
    verify: '1Passwordに保存したパスキーでログインしてください。確認できると、管理画面の認証が有効になります。',
    active: authenticated ? 'パスキーでログイン済みです。' : '1Passwordに保存したパスキーでログインしてください。',
  }[stage];
}

function encode(buffer) {
  return btoa(Array.from(new Uint8Array(buffer), byte => String.fromCharCode(byte)).join(''))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function serialize(credential) {
  if (typeof credential.toJSON === 'function') return credential.toJSON();
  const response = {};
  for (const key of ['clientDataJSON', 'attestationObject', 'authenticatorData', 'signature', 'userHandle']) {
    if (credential.response[key]) response[key] = encode(credential.response[key]);
  }
  return {
    id: credential.id, rawId: encode(credential.rawId), type: credential.type, response,
    clientExtensionResults: credential.getClientExtensionResults(),
  };
}

async function run(action) {
  const register = registration.querySelector('button');
  register.disabled = login.disabled = true;
  statusText.textContent = '';
  try {
    await action();
  } catch (error) {
    statusText.textContent = ['NotAllowedError', 'AbortError'].includes(error.name)
      ? 'パスキーの操作がキャンセルされたか、時間切れになりました。もう一度お試しください。'
      : error.message;
  } finally {
    register.disabled = login.disabled = false;
  }
}

registration.addEventListener('submit', event => {
  event.preventDefault();
  run(async () => {
    const {id, options} = await request('register-options', {code: code.value});
    const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(options);
    const credential = await navigator.credentials.create({publicKey});
    await request('register', {id, credential: serialize(credential)});
    code.value = '';
    await showStage();
    login.focus();
  });
});

login.addEventListener('click', () => run(async () => {
  const {id, options} = await request('login-options', {});
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(options);
  const credential = await navigator.credentials.get({publicKey});
  await request('login', {id, credential: serialize(credential)});
  location.replace('/');
}));

if (window.PublicKeyCredential && PublicKeyCredential.parseCreationOptionsFromJSON) {
  run(showStage);
} else {
  instructions.textContent = 'パスキーに対応したChromeでこの画面を開いてください。';
  back.hidden = false;
}
