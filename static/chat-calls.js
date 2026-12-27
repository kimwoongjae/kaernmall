/* One-to-one work chat calls. Audio is uploaded only after both users consent. */
(() => {
  const panel = document.getElementById('voiceCallPanel');
  if (!panel) return;
  const usersEl = document.getElementById('voiceCallUsers');
  const statusEl = document.getElementById('voiceCallStatus');
  const actions = document.getElementById('voiceCallActions');
  const roomSelect = document.getElementById('voiceCallRoom');
  const remote = document.getElementById('voiceCallRemote');
  const base = '/api/chat/calls';
  const client = crypto.randomUUID ? crypto.randomUUID() : '';
  let current = null, peer = null, stream = null, audioContext = null;
  let processor = null, source = null, mute = null, samples = [], sampleCount = 0;
  let sequence = 0, chunkStart = 0, cursor = 0, iceQueue = [], uploadQueue = Promise.resolve();
  let busy = false, polling = false, finishing = false, recording = false, relayConfigured = false;
  async function loadRooms() {
    const response = await fetch('/api/chat/rooms', {cache: 'no-store'});
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error('채팅방 목록을 불러오지 못했습니다.');
    const selected = String(typeof activeChatRoomId !== 'undefined' ? activeChatRoomId :
      (localStorage.getItem('km_chat_room') || 1));
    roomSelect.replaceChildren();
    for (const room of data.rooms || []) {
      const option = document.createElement('option');
      option.value = String(room.id); option.textContent = room.name;
      roomSelect.appendChild(option);
    }
    if ([...roomSelect.options].some(option => option.value === selected)) roomSelect.value = selected;
  }
  const say = message => { statusEl.textContent = message; };
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function api(path, data) {
    const options = data === undefined ? {cache: 'no-store'} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)
    };
    const response = await fetch(base + path, options);
    const result = await response.json();
    if (!response.ok || result.success === false) throw new Error(result.message || '통화 요청에 실패했습니다.');
    return result;
  }
  function button(label, cls, fn) {
    const el = document.createElement('button');
    el.type = 'button'; el.className = 'btn btn-sm ' + cls; el.textContent = label;
    el.onclick = () => Promise.resolve().then(fn).catch(error => say(error.message));
    return el;
  }
  async function microphone() {
    if (!client || !navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection)
      throw new Error('마이크 통화는 HTTPS 또는 localhost의 지원 브라우저에서 사용할 수 있습니다.');
    stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}, video: false});
    try {
      audioContext = new (window.AudioContext || window.webkitAudioContext)();
      await audioContext.resume();
    } catch (error) {
      stream.getTracks().forEach(t => t.stop()); stream = null;
      throw new Error('음성 녹취를 시작할 수 없습니다.');
    }
  }
  function wav(parts, rate) {
    const length = parts.reduce((n, part) => n + part.length, 0);
    const input = new Float32Array(length);
    let offset = 0;
    for (const part of parts) { input.set(part, offset); offset += part.length; }
    const outRate = 16000, count = Math.floor(length * outRate / rate);
    const buffer = new ArrayBuffer(44 + count * 2), view = new DataView(buffer);
    const str = (pos, value) => { for (let i = 0; i < value.length; i++) view.setUint8(pos + i, value.charCodeAt(i)); };
    str(0, 'RIFF'); view.setUint32(4, 36 + count * 2, true); str(8, 'WAVE'); str(12, 'fmt ');
    view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, outRate, true); view.setUint32(28, outRate * 2, true);
    view.setUint16(32, 2, true); view.setUint16(34, 16, true); str(36, 'data');
    view.setUint32(40, count * 2, true);
    for (let i = 0; i < count; i++) {
      const p = i * rate / outRate, a = Math.floor(p), f = p - a;
      const v = Math.max(-1, Math.min(1, input[a] * (1 - f) + (input[Math.min(a + 1, length - 1)] || 0) * f));
      view.setInt16(44 + i * 2, v < 0 ? v * 32768 : v * 32767, true);
    }
    return new Blob([buffer], {type: 'audio/wav'});
  }
  function flush() {
    if (!sampleCount || !current || !audioContext) return;
    const id = current.id, seq = sequence++, started = chunkStart;
    const blob = wav(samples, audioContext.sampleRate);
    samples = []; sampleCount = 0; chunkStart = Date.now() / 1000;
    uploadQueue = uploadQueue.then(async () => {
      for (let attempt = 0; attempt < 4; attempt++) {
        try {
          const form = new FormData();
          form.append('client_id', client); form.append('sequence', String(seq));
          form.append('started', String(started)); form.append('audio', blob, 'audio.wav');
          const response = await fetch(base + '/' + id + '/audio', {method: 'POST', body: form});
          if (!response.ok) throw new Error('녹취 업로드 실패');
          return;
        } catch (error) {
          if (attempt === 3) { say('일부 음성 저장에 실패했습니다. 네트워크를 확인해주세요.'); return; }
          await sleep(1000 * (attempt + 1));
        }
      }
    });
  }
  function startRecording() {
    if (recording || !audioContext || !stream) return;
    recording = true; chunkStart = Date.now() / 1000;
    source = audioContext.createMediaStreamSource(stream);
    processor = audioContext.createScriptProcessor(4096, 1, 1);
    mute = audioContext.createGain(); mute.gain.value = 0;
    processor.onaudioprocess = event => {
      if (!recording) return;
      const part = new Float32Array(event.inputBuffer.getChannelData(0));
      samples.push(part); sampleCount += part.length;
      if (sampleCount >= audioContext.sampleRate * 20) flush();
    };
    source.connect(processor); processor.connect(mute); mute.connect(audioContext.destination);
  }
  async function signal(kind, data) {
    if (!current) return;
    await api('/' + current.id + '/signals', {client_id: client, kind, data});
  }
  async function connect() {
    if (peer || !current || !stream) return;
    const config = await api('/ice-servers');
    relayConfigured = config.iceServers.some(server => {
      const urls = Array.isArray(server.urls) ? server.urls : [server.urls];
      return urls.some(url => String(url || '').startsWith('turn:') || String(url || '').startsWith('turns:'));
    });
    peer = new RTCPeerConnection({iceServers: config.iceServers});
    stream.getTracks().forEach(track => peer.addTrack(track, stream));
    peer.ontrack = event => {
      remote.srcObject = event.streams[0] || new MediaStream([event.track]);
      remote.classList.remove('d-none');
      remote.play().catch(() => say('소리를 들으려면 오디오 재생을 눌러주세요.'));
    };
    peer.onicecandidate = event => {
      if (event.candidate) signal('ice', event.candidate.toJSON()).catch(error => say(error.message));
    };
    peer.onconnectionstatechange = () => {
      if (!peer) return;
      if (peer.connectionState === 'connected') { startRecording(); say('통화 중 · 양쪽 음성이 녹취됩니다.'); }
      if (peer.connectionState === 'failed') say(relayConfigured
        ? '통화 연결이 실패했습니다. 두 기기 모두 인터넷 연결을 확인한 뒤 다시 걸어주세요.'
        : '통화 연결이 실패했습니다. 현재 TURN 중계 서버가 없습니다. 서로 다른 Wi-Fi·모바일망에서는 TURN 서버 설정이 필요합니다.');
    };
    if (current.caller === client) {
      await peer.setLocalDescription(await peer.createOffer());
      await signal('offer', peer.localDescription.toJSON());
    }
  }
  async function consumeSignals() {
    if (!current) return;
    const result = await api('/' + current.id + '/signals?client_id=' + client + '&after=' + cursor);
    if (result.status !== 'active') {
      if (result.status !== 'ringing') await finish(false, '통화가 종료되었습니다. 녹취를 저장합니다.');
      return;
    }
    await connect();
    for (const item of result.signals) {
      if (item.kind === 'offer' || item.kind === 'answer') {
        await peer.setRemoteDescription(item.data);
        for (const candidate of iceQueue) await peer.addIceCandidate(candidate);
        iceQueue = [];
        if (item.kind === 'offer') {
          await peer.setLocalDescription(await peer.createAnswer());
          await signal('answer', peer.localDescription.toJSON());
        }
      } else if (item.kind === 'ice') {
        if (peer.remoteDescription) await peer.addIceCandidate(item.data);
        else iceQueue.push(item.data);
      }
      cursor = item.id;
    }
  }
  function resetMedia() {
    recording = false;
    if (processor) processor.onaudioprocess = null;
    flush();
    if (source) source.disconnect();
    if (processor) processor.disconnect();
    if (mute) mute.disconnect();
    if (peer) { peer.onicecandidate = null; peer.onconnectionstatechange = null; peer.close(); }
    if (stream) stream.getTracks().forEach(track => track.stop());
    if (audioContext) audioContext.close().catch(() => {});
    remote.srcObject = null; remote.classList.add('d-none');
    peer = stream = audioContext = processor = source = mute = null;
    samples = []; sampleCount = 0; iceQueue = []; cursor = 0; sequence = 0;
  }
  async function finish(send, message) {
    if (finishing) return;
    finishing = true;
    const id = current?.id;
    if (send && id) {
      try { await api('/' + id + '/action', {client_id: client, action: 'end'}); }
      catch (error) { say(error.message); }
    }
    resetMedia();
    await uploadQueue;
    current = null; actions.replaceChildren(); finishing = false;
    say(message || '통화가 종료되었습니다.');
  }
  function showHangup() {
    actions.replaceChildren(button('통화 종료', 'btn-danger', () => finish(true)));
  }
  async function callUser(user) {
    if (busy || current) return;
    if (!roomSelect.value) throw new Error('녹취 저장 채팅방을 선택해주세요.');
    if (!confirm(user.worker + ' 님에게 통화할까요? 양쪽이 동의하면 음성이 Cloudflare에서 텍스트로 변환되어 현재 채팅방에 저장됩니다.')) return;
    busy = true;
    try {
      await microphone();
      const result = await api('', {client_id: client, target: user.client_id, room_id: Number(roomSelect.value), consent: true});
      current = {id: result.call_id, caller: client, callee_name: user.worker};
      setChatToolsExpanded(true);
      panel.open = true; say(user.worker + ' 님에게 연결 요청 중입니다.'); showHangup();
    } catch (error) { resetMedia(); throw error; }
    finally { busy = false; }
  }
  function incoming(call) {
    current = call; panel.open = true;
    setChatToolsExpanded(true);
    const roomName = [...roomSelect.options].find(option => Number(option.value) === call.room_id)?.textContent || '선택된 채팅방';
    say(call.caller_name + ' 님의 통화 요청입니다. 수락하면 음성이 텍스트로 변환되어 ' + roomName + '에 저장됩니다.');
    actions.replaceChildren(button('녹취 동의 및 수락', 'btn-primary', async () => {
      if (busy) return;
      busy = true;
      try {
        await microphone();
        await api('/' + call.id + '/action', {client_id: client, action: 'accept', consent: true});
        showHangup(); say('통화 연결 중입니다.');
      } catch (error) { resetMedia(); throw error; }
      finally { busy = false; }
    }), button('거절', 'btn-outline-secondary', async () => {
      await api('/' + call.id + '/action', {client_id: client, action: 'decline'});
      current = null; actions.replaceChildren(); say('통화 요청을 거절했습니다.');
    }));
  }
  async function poll() {
    if (polling || busy || finishing) return;
    polling = true;
    try {
      const state = await api('/presence', {client_id: client, worker: getWorkerName()});
      usersEl.replaceChildren();
      if (!state.users.length) usersEl.textContent = '현재 다른 채팅 접속자가 없습니다.';
      for (const user of state.users) {
        const el = button(user.worker + ' 통화', 'btn-outline-primary', () => callUser(user));
        el.disabled = !!current || !state.transcription_available;
        usersEl.appendChild(el);
      }
      if (!state.transcription_available) say('서버에 Cloudflare AI 설정이 필요합니다.');
      if (!current) {
        const call = state.calls.find(c => c.callee === client && c.status === 'ringing');
        if (call) incoming(call);
      }
      if (current && !busy) {
        const live = state.calls.find(c => c.id === current.id);
        if (live?.status === 'active' || (!live && peer)) await consumeSignals();
        else if (!live && current && !busy) await consumeSignals();
        else if (live && live.caller === client && live.status === 'active') await consumeSignals();
      }
    } catch (error) { if (current) say(error.message); }
    finally { polling = false; }
  }
  if (!client) { say('HTTPS 또는 localhost에서 통화 기능을 사용할 수 있습니다.'); return; }
  window.addEventListener('beforeunload', event => {
    if (current || finishing) { event.preventDefault(); event.returnValue = ''; }
  });
  window.addEventListener('pagehide', () => {
    navigator.sendBeacon(base + '/leave', new Blob([JSON.stringify({client_id: client})], {type: 'application/json'}));
    if (current) {
      const body = new Blob([JSON.stringify({client_id: client, action: 'end'})], {type: 'application/json'});
      navigator.sendBeacon(base + '/' + current.id + '/action', body);
    }
  });
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
  loadRooms().catch(error => say(error.message));
  poll(); setInterval(poll, 2000);
})();
