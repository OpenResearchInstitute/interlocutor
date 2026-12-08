// Data channel features for the Opulent Voice web interface: sending files
// and showing file transfers (both directions) in the message history.
//
// Accessibility notes, so the next person keeps them working:
//  - Everything is a real <button>, <a> or <progress>; nothing needs a mouse.
//    Drag and drop exists only as an extra way to choose a file.
//  - Choosing a file does NOT transmit. A confirmation panel says what will
//    be sent and how long it keeps the transmitter busy; focus moves to it.
//  - A transfer's progress changes twice a second. Its bubble is marked
//    aria-live="off" so screen readers are not flooded; instead we announce
//    the start, each quarter of the way, and the outcome, in plain sentences.
//  - State is always written out in words ("Verified", "Incomplete"),
//    never shown by colour alone.

let dataChannelInfo = { available: false };
let chosenFile = null;
const transferMilestones = {};   // transfer key -> last announced quarter (0-4)
const announcedOutcomes = {};    // transfer key -> the final state already announced

// ---------------------------------------------------------------------------
// Set-up
// ---------------------------------------------------------------------------

function setupFileTransfer() {
	const sendFileButton = document.getElementById('send-file-button');
	const fileInput = document.getElementById('file-input');
	const confirmSend = document.getElementById('file-confirm-send');
	const confirmCancel = document.getElementById('file-confirm-cancel');
	const confirmPanel = document.getElementById('file-confirm');
	const chatPanel = document.getElementById('chat-panel');
	if (!sendFileButton || !fileInput) return;

	sendFileButton.addEventListener('click', () => fileInput.click());

	fileInput.addEventListener('change', () => {
		if (fileInput.files.length > 0) {
			offerFile(fileInput.files[0]);
		}
		fileInput.value = '';   // so choosing the same file again still fires 'change'
	});

	confirmSend.addEventListener('click', uploadChosenFile);
	confirmCancel.addEventListener('click', () => closeFileConfirm(true));
	confirmPanel.addEventListener('keydown', (e) => {
		if (e.key === 'Escape') {
			e.stopPropagation();
			closeFileConfirm(true);
		}
	});

	// Drag and drop: an optional shortcut to the same confirmation panel.
	chatPanel.addEventListener('dragover', (e) => {
		if (dataChannelInfo.available && e.dataTransfer.types.includes('Files')) {
			e.preventDefault();
			chatPanel.classList.add('file-drag-over');
		}
	});
	chatPanel.addEventListener('dragleave', () => chatPanel.classList.remove('file-drag-over'));
	chatPanel.addEventListener('drop', (e) => {
		chatPanel.classList.remove('file-drag-over');
		if (dataChannelInfo.available && e.dataTransfer.files.length > 0) {
			e.preventDefault();
			offerFile(e.dataTransfer.files[0]);
		}
	});
}

// Called from app.js when the connection comes up or goes down.
function updateFileControls(connected) {
	const sendFileButton = document.getElementById('send-file-button');
	if (sendFileButton) {
		sendFileButton.disabled = !(connected && dataChannelInfo.available);
	}
	if (!connected) {
		closeFileConfirm(false);
	}
}

// Called from the WebSocket handler with the server's initial status.
function updateDataChannelInfo(info) {
	dataChannelInfo = info || { available: false };
	updateFileControls(true);

	const networkStatus = document.getElementById('data-network-status');
	if (networkStatus) {
		const nic = dataChannelInfo.network_interface;
		networkStatus.textContent = nic
			? `Network interface ${nic.name} is on. Address ${nic.address}.`
			: '';
		networkStatus.hidden = !nic;
	}
}

// ---------------------------------------------------------------------------
// Choosing and confirming a file
// ---------------------------------------------------------------------------

function offerFile(file) {
	const panel = document.getElementById('file-confirm');
	const description = document.getElementById('file-confirm-description');
	const problem = document.getElementById('file-confirm-problem');
	const confirmSend = document.getElementById('file-confirm-send');

	chosenFile = file;
	const size = formatFileSize(file.size);
	let cannotSend = '';
	if (file.size === 0) {
		cannotSend = 'This file is empty, so there is nothing to send.';
	} else if (file.size > dataChannelInfo.max_file_bytes) {
		cannotSend = `This file is too large to send. The limit is ${formatFileSize(dataChannelInfo.max_file_bytes)}.`;
	}

	if (cannotSend) {
		description.textContent = `${file.name}, ${size}.`;
		problem.textContent = cannotSend;
		problem.hidden = false;
		confirmSend.hidden = true;
	} else {
		const airTime = formatDuration(file.size / dataChannelInfo.bytes_per_second);
		description.textContent =
			`${file.name}, ${size}. Sending takes about ${airTime} of air time. ` +
			`Your transmitter stays on for that long. Voice still comes first: ` +
			`if you press Push to Talk, the file waits and then carries on.`;
		problem.hidden = true;
		confirmSend.hidden = false;
	}

	panel.hidden = false;
	// Move focus to the decision, so keyboard and screen reader users land on it.
	(cannotSend ? document.getElementById('file-confirm-cancel') : confirmSend).focus();
	announceToScreenReader(cannotSend
		? `${file.name}. ${cannotSend}`
		: `Ready to send ${file.name}, ${size}. Confirm or cancel.`);
}

function closeFileConfirm(returnFocus) {
	const panel = document.getElementById('file-confirm');
	if (!panel || panel.hidden) return;
	panel.hidden = true;
	chosenFile = null;
	if (returnFocus) {
		document.getElementById('send-file-button').focus();
	}
}

async function uploadChosenFile() {
	const file = chosenFile;
	if (!file) return;
	closeFileConfirm(true);

	const form = new FormData();
	form.append('file', file, file.name);
	try {
		const response = await fetch('/api/files/send', { method: 'POST', body: form });
		if (!response.ok) {
			let reason = `The server refused the file (error ${response.status}).`;
			try {
				reason = (await response.json()).detail || reason;
			} catch (ignored) { /* keep the generic reason */ }
			throw new Error(reason);
		}
		addLogEntry(`File queued for sending: ${file.name}`, 'info');
		// The transfer's bubble appears when the server's first update arrives.
	} catch (error) {
		showNotification(`Could not send ${file.name}: ${error.message}`, 'error');
		announceToScreenReader(`Could not send ${file.name}. ${error.message}`);
		addLogEntry(`File send failed: ${error.message}`, 'error');
	}
}

// ---------------------------------------------------------------------------
// Showing transfers in the message history
// ---------------------------------------------------------------------------

// One function for live updates AND for history loaded after a refresh,
// so both always look the same.
function handleFileTransferUpdate(entry, fromHistory = false) {
	const transfer = entry.transfer;
	if (!transfer) return;

	const messageHistory = document.getElementById('message-history');
	const elementId = `transfer-${cssSafeId(transfer.key)}`;
	let bubble = document.getElementById(elementId);
	const isNew = !bubble;
	if (isNew) {
		bubble = createFileTransferElement(elementId, entry);
		messageHistory.appendChild(bubble);
		scrollToBottom(messageHistory);
	}
	renderFileTransfer(bubble, transfer);
	if (!fromHistory) {
		announceFileTransfer(transfer, isNew);
	}
}

function createFileTransferElement(elementId, entry) {
	const transfer = entry.transfer;
	const outgoing = transfer.direction === 'outgoing';

	const bubble = document.createElement('div');
	bubble.id = elementId;
	bubble.className = `message ${outgoing ? 'outgoing' : 'incoming'} file-transfer`;
	bubble.setAttribute('role', 'group');
	bubble.setAttribute('aria-live', 'off');   // see the notes at the top of this file

	const title = document.createElement('div');
	title.className = 'file-transfer-title';
	title.id = `${elementId}-title`;
	bubble.setAttribute('aria-labelledby', title.id);
	bubble.appendChild(title);

	const progress = document.createElement('progress');
	progress.className = 'file-transfer-progress';
	progress.max = 100;
	bubble.appendChild(progress);

	const status = document.createElement('div');
	status.className = 'file-transfer-status';
	bubble.appendChild(status);

	const actions = document.createElement('div');
	actions.className = 'file-transfer-actions';
	bubble.appendChild(actions);

	const meta = document.createElement('div');
	meta.className = 'message-meta';
	const from = document.createElement('span');
	from.className = 'message-from';
	from.textContent = outgoing ? 'You' : transfer.station;
	meta.appendChild(from);
	const time = document.createElement('span');
	time.className = 'message-time';
	const date = new Date(entry.timestamp);
	time.textContent = date.toLocaleTimeString();
	time.setAttribute('title', date.toLocaleString());
	meta.appendChild(time);
	bubble.appendChild(meta);

	return bubble;
}

const TRANSFER_STATE_LABELS = {
	queued: 'Waiting',
	sending: 'Sending',
	sent: 'Sent',
	receiving: 'Receiving',
	complete: 'Verified',
	incomplete: 'Incomplete',
	failed: 'Failed',
	cancelled: 'Cancelled'
};

function renderFileTransfer(bubble, transfer) {
	const outgoing = transfer.direction === 'outgoing';
	const name = transfer.name || 'file (name not received yet)';
	const percent = transfer.chunks_total > 0
		? Math.round(100 * transfer.chunks_done / transfer.chunks_total)
		: 0;
	const inProgress = ['queued', 'sending', 'receiving'].includes(transfer.state);

	bubble.dataset.state = transfer.state;

	const title = bubble.querySelector('.file-transfer-title');
	title.textContent = `${outgoing ? 'File to send' : 'File from ' + transfer.station}: ${name}`;

	const progress = bubble.querySelector('.file-transfer-progress');
	progress.value = percent;
	progress.setAttribute('aria-label', `${name}: ${percent} percent ${outgoing ? 'sent' : 'received'}`);
	progress.hidden = !inProgress;

	// The state in a word, then the server's plain-language sentence.
	const status = bubble.querySelector('.file-transfer-status');
	status.textContent = '';
	const label = document.createElement('strong');
	label.className = 'file-transfer-state';
	label.textContent = (TRANSFER_STATE_LABELS[transfer.state] || transfer.state) + '. ';
	status.appendChild(label);
	let sentence = transfer.summary;
	if (transfer.state === 'sending' && transfer.seconds_remaining > 0) {
		sentence += ` About ${formatDuration(transfer.seconds_remaining)} left.`;
	}
	status.appendChild(document.createTextNode(sentence));

	const actions = bubble.querySelector('.file-transfer-actions');
	const hadFocus = actions.contains(document.activeElement);
	actions.textContent = '';
	if (outgoing && (transfer.state === 'queued' || transfer.state === 'sending')) {
		const cancel = document.createElement('button');
		cancel.type = 'button';
		cancel.className = 'file-action-button';
		cancel.textContent = 'Cancel sending';
		cancel.setAttribute('aria-label', `Cancel sending ${name}`);
		cancel.addEventListener('click', () => {
			sendWebSocketMessage('cancel_file_transfer', { transfer_id: transfer.transfer_id });
		});
		actions.appendChild(cancel);
		if (hadFocus) cancel.focus();   // rebuilt every update: don't drop the user's focus
	} else if (!outgoing && transfer.state === 'complete') {
		const link = document.createElement('a');
		link.className = 'file-action-button';
		link.href = `/api/files/received?key=${encodeURIComponent(transfer.key)}`;
		link.setAttribute('download', name);
		// The file is already saved on the computer running Interlocutor
		// (the status sentence says where). This link is for getting a
		// copy onto whatever device the browser is on, which may be a
		// different one.
		link.textContent = 'Download a copy to this device';
		link.setAttribute('aria-label', `Download a copy to this device: ${name}`);
		actions.appendChild(link);
	} else if (hadFocus) {
		// The button the user was on has gone (transfer ended). Put focus
		// somewhere sensible instead of letting it fall to the top of the page.
		const messageInput = document.getElementById('message-input');
		if (messageInput) messageInput.focus();
	}
}

function announceFileTransfer(transfer, isNew) {
	const name = transfer.name || 'a file';
	const outgoing = transfer.direction === 'outgoing';
	const inProgress = ['queued', 'sending', 'receiving'].includes(transfer.state);

	if (!inProgress) {
		// The outcome: announced and logged once. (The server can report a
		// final state more than once, for example "cancelled" when Cancel
		// is pressed and again when the cancel notice has gone out.)
		if (announcedOutcomes[transfer.key] === transfer.state) return;
		announcedOutcomes[transfer.key] = transfer.state;
		delete transferMilestones[transfer.key];
		announceToScreenReader(transfer.summary);
		const level = (transfer.state === 'complete' || transfer.state === 'sent') ? 'success' : 'warning';
		addLogEntry(transfer.summary, level);
		if (!outgoing) {
			showNotification(transfer.summary, transfer.state === 'complete' ? 'success' : 'warning');
		}
		return;
	}

	// Back in progress (a re-send is filling the holes of an incomplete
	// file): its next outcome is news again.
	delete announcedOutcomes[transfer.key];

	if (isNew) {
		transferMilestones[transfer.key] = 0;
		announceToScreenReader(outgoing
			? `Sending ${name}, ${transfer.size_text}.`
			: `${transfer.station} is sending ${name}, ${transfer.size_text}.`);
		addLogEntry(transfer.summary, 'info');
		return;
	}

	// Quarter-way announcements only.
	if (transfer.chunks_total > 0) {
		const quarter = Math.floor(4 * transfer.chunks_done / transfer.chunks_total);
		if (quarter > (transferMilestones[transfer.key] || 0) && quarter < 4) {
			transferMilestones[transfer.key] = quarter;
			announceToScreenReader(`${name}: ${quarter * 25} percent ${outgoing ? 'sent' : 'received'}.`);
		}
	}
}

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

function formatFileSize(bytes) {
	if (bytes < 1000) return `${bytes} bytes`;
	if (bytes < 1000000) return `${(bytes / 1000).toFixed(1)} kB`;
	return `${(bytes / 1000000).toFixed(1)} MB`;
}

function formatDuration(seconds) {
	seconds = Math.max(1, Math.round(seconds));
	if (seconds < 60) return seconds === 1 ? '1 second' : `${seconds} seconds`;
	const minutes = Math.floor(seconds / 60);
	const rest = seconds % 60;
	const minuteText = minutes === 1 ? '1 minute' : `${minutes} minutes`;
	return rest === 0 ? minuteText : `${minuteText} ${rest} seconds`;
}

function cssSafeId(text) {
	return String(text).replace(/[^A-Za-z0-9_-]/g, '_');
}

document.addEventListener('DOMContentLoaded', setupFileTransfer);
