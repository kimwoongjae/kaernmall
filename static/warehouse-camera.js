// Browsers expose camera labels only after permission. Device labels vary by phone.
const warehouseCameraKey = 'kaeru_main_camera_v1';

// Decode a photo captured by the device camera using the same QR library.
async function scanWarehousePhoto(file, formats) {
    if (typeof Html5Qrcode === 'undefined') throw new Error('QR 인식기를 불러오지 못했습니다. 페이지를 새로고침해주세요.');
    const host = document.createElement('div');
    host.id = 'warehouse-photo-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    host.style.cssText = 'position:fixed;left:-10000px;top:0;width:320px;';
    document.body.appendChild(host);
    let scanner;
    try {
        scanner = new Html5Qrcode(host.id, { formatsToSupport: formats });
        return await scanner.scanFileV2(file, false);
    } finally {
        if (scanner) { try { scanner.clear(); } catch (_) {} }
        host.remove();
    }
}

async function warehouseCameraDevices() {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio: false });
    stream.getTracks().forEach(track => track.stop());
    return (await navigator.mediaDevices.enumerateDevices()).filter(device => device.kind === 'videoinput');
}

async function warehouseCameraSource() {
    try {
        const devices = await warehouseCameraDevices();
        const saved = localStorage.getItem(warehouseCameraKey);
        if (saved && devices.some(device => device.deviceId === saved)) return saved;
        const score = label => {
            const name = (label || '').toLowerCase();
            let value = /back|rear|environment|후면|후방|背面|外側/.test(name) ? 10 : 0;
            if (/main|primary|standard|wide|기본|광각|標準|メイン/.test(name)) value += 5;
            if (/ultra|초광각|超広角|tele|망원|望遠|front|user|전면|前面/.test(name)) value -= 30;
            return value;
        };
        const ranked = devices.map(device => ({ device, score: score(device.label) })).sort((a, b) => b.score - a.score);
        if (ranked.length && ranked[0].score > 0) return ranked[0].device.deviceId;
    } catch (_) { /* Let the scanner request permission or report the error. */ }
    return { facingMode: 'environment' };
}

async function startWarehouseScanner(scanner, config, onSuccess, onError) {
    const source = await warehouseCameraSource();
    const options = { ...config, videoConstraints: { ...(config.videoConstraints || {}) } };
    if (typeof source === 'string') {
        delete options.videoConstraints.facingMode;
        options.videoConstraints.deviceId = { exact: source };
    } else {
        options.videoConstraints.facingMode = { ideal: 'environment' };
    }
    try {
        return await scanner.start(source, options, onSuccess, onError);
    } catch (error) {
        if (typeof source !== 'string') throw error;
        localStorage.removeItem(warehouseCameraKey);
        delete options.videoConstraints.deviceId;
        options.videoConstraints.facingMode = { ideal: 'environment' };
        return scanner.start({ facingMode: 'environment' }, options, onSuccess, onError);
    }
}

async function chooseWarehouseCamera() {
    if (!window.isSecureContext || !navigator.mediaDevices) {
        alert('카메라 설정은 HTTPS 주소에서 사용할 수 있습니다.');
        return;
    }
    try {
        const devices = await warehouseCameraDevices();
        if (!devices.length) { alert('카메라를 찾지 못했습니다.'); return; }
        const choice = prompt('기본 후면 광각 카메라 번호를 입력하세요.\n' +
            devices.map((device, i) => `${i + 1}. ${device.label || '카메라 ' + (i + 1)}`).join('\n') +
            '\n0. 자동 선택');
        if (choice === null) return;
        if (choice.trim() === '0') localStorage.removeItem(warehouseCameraKey);
        else {
            const index = Number(choice) - 1;
            if (!Number.isInteger(index) || !devices[index]) { alert('카메라 번호를 확인해주세요.'); return; }
            localStorage.setItem(warehouseCameraKey, devices[index].deviceId);
        }
        alert('카메라 설정을 저장했습니다. 실행 중인 카메라는 정지한 뒤 다시 시작해주세요.');
    } catch (error) { alert('카메라 설정 오류: ' + error); }
}
