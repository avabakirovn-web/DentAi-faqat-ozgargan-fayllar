import { Content } from '@google/genai';
import { processPatientMessage, processAdminCopilotMessage, transcribeAudioMessage } from './ai_agent.ts';
import {
  db,
  Clinic,
  upsertUser,
  getRecentChatHistory,
  registerAdminChat,
  getAdminChatIds,
  isLocationAlreadySent,
  markLocationSent
} from './database.ts';

// ============================================================================
// MULTI-BOT ARCHITECTURE:
// 1-Bot (TELEGRAM_BOT_TOKEN): Strictly for patients (Zero admin commands/buttons)
// 2-Bot (TELEGRAM_ADMIN_BOT_TOKEN): Strictly for clinic owners & doctors (/admin-app + live alerts)
// ============================================================================
const DEFAULT_ADMIN_BOT_TOKEN = '';  // token faqat muhit o'zgaruvchisidan olinadi

let isPatientBotPolling = false;
let patientLastUpdateId = 0;

let isAdminBotPolling = false;
let adminLastUpdateId = 0;

export function getPatientBotToken(): string {
  return (process.env.TELEGRAM_BOT_TOKEN || '').trim();
}

export function getAdminBotToken(): string {
  return (process.env.TELEGRAM_ADMIN_BOT_TOKEN || DEFAULT_ADMIN_BOT_TOKEN).trim();
}

export function getAdminMiniAppUrl(): string {
  const baseUrl = (
    process.env.WEBAPP_URL ||
    process.env.RENDER_EXTERNAL_URL ||
    process.env.APP_URL ||
    'https://ais-pre-4mfpuvaupyl4eyn4mmbhz7-70554884992.europe-west2.run.app'
  ).replace(/\/+$/, '');
  return `${baseUrl}/admin-app`;
}

function getAdminWebAppInlineMarkup() {
  return {
    inline_keyboard: [
      [
        {
          text: '📊 Boshqaruv panelini ochish',
          web_app: { url: getAdminMiniAppUrl() }
        }
      ]
    ]
  };
}

function escapeTelegramHtml(str: string): string {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

const processedPatientMessages = new Set<string>();
const processedAdminMessages = new Set<string>();

function claimMessageOnce(bucket: Set<string>, chatId: number | string, messageId: number | string): boolean {
  const key = `${chatId}:${messageId}`;
  if (bucket.has(key)) return false;
  bucket.add(key);
  if (bucket.size > 2000) {
    bucket.clear();
    bucket.add(key);
  }
  return true;
}

function formatTelegramReply(markdownText: string): string {
  const cleaned = String(markdownText || '')
    .trim()
    .replace(/<\s*b\s*>/gi, '[[B_OPEN]]')
    .replace(/<\s*\/\s*b\s*>/gi, '[[B_CLOSE]]')
    .replace(/<\s*i\s*>/gi, '[[I_OPEN]]')
    .replace(/<\s*\/\s*i\s*>/gi, '[[I_CLOSE]]')
    .replace(/<\s*code\s*>/gi, '[[CODE_OPEN]]')
    .replace(/<\s*\/\s*code\s*>/gi, '[[CODE_CLOSE]]');

  return cleaned
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/\*\*(.+?)\*\*/g, '[[B_OPEN]]$1[[B_CLOSE]]')
    .replace(/(?<!\*)\*([^*\n]+?)\*(?!\*)/g, '[[I_OPEN]]$1[[I_CLOSE]]')
    .replace(/\[\[B_OPEN\]\]/g, '<b>')
    .replace(/\[\[B_CLOSE\]\]/g, '</b>')
    .replace(/\[\[I_OPEN\]\]/g, '<i>')
    .replace(/\[\[I_CLOSE\]\]/g, '</i>')
    .replace(/\[\[CODE_OPEN\]\]/g, '<code>')
    .replace(/\[\[CODE_CLOSE\]\]/g, '</code>');
}

async function sendTelegramMessage(
  token: string,
  chatId: number | string,
  text: string,
  replyMarkup?: Record<string, unknown>,
  alreadyHtml = false
) {
  const url = `https://api.telegram.org/bot${token}/sendMessage`;
  const htmlText = alreadyHtml ? text : formatTelegramReply(text);

  try {
    await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chat_id: chatId,
        text: htmlText,
        parse_mode: 'HTML',
        ...(replyMarkup ? { reply_markup: replyMarkup } : {})
      })
    });
  } catch (err) {
    console.error('Telegram sendMessage error:', err);
  }
}

async function sendChatAction(token: string, chatId: number | string, action: 'typing' | 'record_voice' = 'typing') {
  try {
    await fetch(`https://api.telegram.org/bot${token}/sendChatAction`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_id: chatId, action })
    });
  } catch {
    // ignore
  }
}

async function downloadTelegramVoiceAsBase64(token: string, fileId: string): Promise<string | null> {
  try {
    const fileRes = await fetch(`https://api.telegram.org/bot${token}/getFile?file_id=${encodeURIComponent(fileId)}`);
    const fileData = (await fileRes.json()) as { ok?: boolean; result?: { file_path?: string } };
    const filePath = fileData?.result?.file_path;
    if (!filePath) return null;

    const audioRes = await fetch(`https://api.telegram.org/file/bot${token}/${filePath}`);
    if (!audioRes.ok) return null;

    const arrayBuffer = await audioRes.arrayBuffer();
    return Buffer.from(arrayBuffer).toString('base64');
  } catch (err) {
    console.error('Telegram voice download error:', err);
    return null;
  }
}

/**
 * Loads the last 10 messages for `sessionId` from SQLite (`chat_messages`) and converts
 * them into Gemini `Content[]` format (`user` and `model` roles).
 */
function loadUserChatHistoryForGemini(sessionId: string): Content[] {
  const rows = getRecentChatHistory(sessionId, 10);
  const rawTurns: { role: 'user' | 'model'; text: string }[] = [];

  for (const r of rows) {
    const role: 'user' | 'model' = r.sender === 'user' ? 'user' : 'model';
    const text = (r.message === '/start' ? 'Assalomu alaykum!' : r.message || '').trim();
    if (!text) continue;
    rawTurns.push({ role, text });
  }

  const merged: Content[] = [];
  for (const turn of rawTurns) {
    if (merged.length > 0 && merged[merged.length - 1].role === turn.role) {
      const prev = merged[merged.length - 1].parts?.[0]?.text || '';
      merged[merged.length - 1].parts = [{ text: `${prev}\n${turn.text}`.trim() }];
    } else {
      merged.push({
        role: turn.role,
        parts: [{ text: turn.text }]
      });
    }
  }

  while (merged.length > 0 && merged[0].role === 'model') {
    merged.shift();
  }

  return merged;
}

/**
 * Sends a real-time notification via Bot #2 (Admin & Doctor Management Bot)
 * whenever a new patient books an appointment.
 */
export async function notifyAdminBotNewAppointment(params: {
  appointmentId: number;
  patientName: string;
  patientPhone: string;
  serviceName: string;
  doctorName: string;
  appointmentDate: string;
  appointmentTime: string;
  complaint?: string;
  urgency?: string;
  channel?: string;
}) {
  const adminToken = getAdminBotToken();
  if (!adminToken) {
    console.error('Admin Bot notification skipped: missing TELEGRAM_ADMIN_BOT_TOKEN');
    return;
  }

  const adminChatIds = getAdminChatIds();
  const complaintText = (params.complaint || params.serviceName || "Stomatologik ko'rik").trim();
  const formattedTime = `${params.appointmentDate} ${params.appointmentTime}`.trim();
  const safeName = (params.patientName || 'Hurmatli bemor').trim();
  const safePhone = (params.patientPhone || "Ko'rsatilmagan").trim();
  const rawDoc = (params.doctorName || 'Dr. Sardor Rahimov').trim();
  const safeDoc = rawDoc.toLowerCase().startsWith('dr') ? rawDoc : `Dr. ${rawDoc}`;

  const adminText =
    `🔔 Yangi bemor yozildi!\n` +
    `👤 Bemor: ${escapeTelegramHtml(safeName)}\n` +
    `📞 Tel: ${escapeTelegramHtml(safePhone)}\n` +
    `🩺 Shifokor: ${escapeTelegramHtml(safeDoc)}\n` +
    `📅 Vaqt: ${escapeTelegramHtml(formattedTime)}`;

  const inlineMarkup = getAdminWebAppInlineMarkup();
  const deliveredChats: string[] = [];

  for (const chatId of adminChatIds) {
    try {
      await sendTelegramMessage(adminToken, chatId, adminText, inlineMarkup, true);
      deliveredChats.push(chatId);
    } catch (err) {
      console.error(`Admin Bot #2 notification failed for chat_id=${chatId}:`, err);
    }
  }

  try {
    db.prepare(`
      INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
      VALUES ('TelegramAdmin', 'appointment.booked', ?, 200, ?)
    `).run(
      JSON.stringify(
        {
          bot: 'AdminBot_2',
          appointment_id: params.appointmentId,
          patient_name: safeName,
          patient_phone: safePhone,
          doctor_name: safeDoc,
          appointment_date: params.appointmentDate,
          appointment_time: params.appointmentTime,
          complaint: complaintText,
          delivered_admin_chats: deliveredChats
        },
        null,
        2
      ),
      new Date().toISOString()
    );
  } catch (err) {
    console.error('Webhook log error for AdminBot_2:', err);
  }
}

async function dispatchDeferredTelegramLocationPin(
  token: string,
  chatId: number | string,
  sessionId: string,
  toolCalls: Array<{ name: string; args: Record<string, unknown>; result: Record<string, unknown> }>
) {
  let shouldSendPin = false;
  let appointmentId: number | undefined;

  for (const tc of toolCalls || []) {
    if (!tc || typeof tc !== 'object') continue;
    const res = (tc.result || {}) as Record<string, unknown>;
    if (
      (tc.name === 'book_appointment_to_crm_and_calendar' || tc.name === 'book_appointment') &&
      Boolean(res.booked)
    ) {
      shouldSendPin = true;
      if (res.appointment_id && !Number.isNaN(Number(res.appointment_id))) {
        appointmentId = Number(res.appointment_id);
      }
    } else if (tc.name === 'send_clinic_location' && res.status !== 'already_sent') {
      shouldSendPin = true;
    }
  }

  if (!shouldSendPin) return;
  if (isLocationAlreadySent(sessionId, appointmentId)) return;

  const clinic = db.prepare('SELECT * FROM clinics WHERE id = 1').get() as unknown as Clinic & {
    latitude?: number;
    longitude?: number;
  };
  const lat = Number(process.env.CLINIC_LATITUDE || clinic?.latitude || 41.340839);
  const lon = Number(process.env.CLINIC_LONGITUDE || clinic?.longitude || 69.286759);

  try {
    await fetch(`https://api.telegram.org/bot${token}/sendLocation`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chat_id: chatId,
        latitude: lat,
        longitude: lon
      })
    });
    markLocationSent(sessionId, appointmentId);
  } catch (err) {
    console.error('Telegram sendLocation error:', err);
  }
}

// ============================================================================
// 1-BOT POLLING LOOP: PATIENT BOT ONLY (No Admin Commands or Buttons)
// ============================================================================
async function configurePatientBotMenu(token: string) {
  try {
    await fetch(`https://api.telegram.org/bot${token}/setMyCommands`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        commands: [
          { command: 'start', description: 'Shifokor-maslahatchi bilan suhbatni boshlash' },
          { command: 'help', description: "Klinika va xizmatlar haqida ma'lumot" }
        ]
      })
    });
    // Ensure default menu button (remove any old admin WebApp menu button from patient bot)
    await fetch(`https://api.telegram.org/bot${token}/setChatMenuButton`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        menu_button: { type: 'default' }
      })
    });
  } catch {
    // ignore
  }
}

async function pollPatientBotLoop(token: string) {
  try {
    await fetch(`https://api.telegram.org/bot${token}/deleteWebhook?drop_pending_updates=false`);
    await configurePatientBotMenu(token);
  } catch {
    // ignore
  }

  while (isPatientBotPolling) {
    try {
      const url = `https://api.telegram.org/bot${token}/getUpdates?offset=${
        patientLastUpdateId + 1
      }&timeout=25&allowed_updates=${encodeURIComponent(JSON.stringify(['message']))}`;

      const res = await fetch(url);
      if (!res.ok) {
        await new Promise((r) => setTimeout(r, 3000));
        continue;
      }

      const data = (await res.json()) as { ok?: boolean; result?: any[] };
      if (!data.ok || !Array.isArray(data.result)) {
        await new Promise((r) => setTimeout(r, 2000));
        continue;
      }

      for (const update of data.result) {
        patientLastUpdateId = Math.max(patientLastUpdateId, update.update_id);
        const msg = update.message;
        if (!msg || !msg.chat) continue;
        if (!claimMessageOnce(processedPatientMessages, msg.chat.id, msg.message_id || update.update_id)) continue;

        const chatId = msg.chat.id;
        const sessionId = `tg_${chatId}`;
        const firstName = msg.from?.first_name || '';
        const lastName = msg.from?.last_name || '';
        const fullName = `${firstName} ${lastName}`.trim() || 'Telegram Mijoz';
        const username = msg.from?.username ? `@${msg.from.username}` : '';

        upsertUser({
          userId: sessionId,
          fullName,
          username,
          channel: 'telegram'
        });

        await sendChatAction(token, chatId, 'typing');

        // 1. Handle Voice Messages (.ogg)
        if (msg.voice && msg.voice.file_id) {
          const base64Audio = await downloadTelegramVoiceAsBase64(token, msg.voice.file_id);
          const transcript = (await transcribeAudioMessage(base64Audio || '', 'audio/ogg')).trim();
          if (!transcript) {
            await sendTelegramMessage(
              token,
              chatId,
              'Ovozingiz unchalik aniq eshitilmadi, iltimos, qayta yozib yuboring yoki yozma shaklda bildiring.'
            );
            continue;
          }
          const priorHistory = loadUserChatHistoryForGemini(sessionId);
          const aiResponse = await processPatientMessage(
            sessionId,
            transcript,
            'voice',
            true,
            fullName,
            username,
            priorHistory
          );
          const cleanVoiceReply = aiResponse.reply.replace(/\*\*(.*?)\*\*/g, '$1').replace(/\*\*/g, '');
          await sendTelegramMessage(token, chatId, cleanVoiceReply);
          await dispatchDeferredTelegramLocationPin(token, chatId, sessionId, aiResponse.toolCalls);
          continue;
        }

        // 2. Handle Text Messages (Strictly Patient Queries — NO /admin commands)
        if (typeof msg.text === 'string' && msg.text.trim().length > 0) {
          const rawText = msg.text.trim();

          if (rawText === '/help') {
            await sendTelegramMessage(
              token,
              chatId,
              `🦷 Orzu Stom Clinic — 24/7 Shifokor-Maslahatchi va Qabul Boti\n\n` +
                `Men sizga quyidagi masalalarda yordam beraman:\n` +
                `• Tish og'rig'i va shikoyatingiz bo'yicha dastlabki maslahat\n` +
                `• Xizmatlarimiz (plomba, mikroskop ostida kanal davolash, Osstem/Straumann implant, breket, AirFlow tozalash) narxlari\n` +
                `• Bo'sh vaqtlarni tekshirish va shifokor qabuliga onlayn yozilish\n` +
                `• Ovozli xabar (.ogg) orqali murojaat qilish\n\n` +
                `Savolingizni yoki shikoyatingizni yozib yuboring!`
            );
            continue;
          }

          const userPrompt =
            rawText === '/start' || rawText.startsWith('/start ')
              ? `Assalomu alaykum! Mening ismim ${fullName}. Klinikangiz, xizmatlar va bo'sh vaqtlar haqida ma'lumot bering.`
              : rawText;

          const priorHistory = loadUserChatHistoryForGemini(sessionId);
          const aiResponse = await processPatientMessage(
            sessionId,
            userPrompt,
            'telegram',
            false,
            fullName,
            username,
            priorHistory
          );
          const cleanTextReply = aiResponse.reply.replace(/\*\*(.*?)\*\*/g, '$1').replace(/\*\*/g, '');
          await sendTelegramMessage(token, chatId, cleanTextReply);
          await dispatchDeferredTelegramLocationPin(token, chatId, sessionId, aiResponse.toolCalls);
        }
      }
    } catch (err) {
      console.error('Patient Bot #1 polling error:', err);
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
}

// ============================================================================
// 2-BOT POLLING LOOP: CLINIC OWNER & DOCTOR ADMIN BOT
// ============================================================================
async function configureAdminBotMenu(token: string, chatId?: number | string) {
  try {
    if (!chatId) {
      await fetch(`https://api.telegram.org/bot${token}/setMyCommands`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          commands: [{ command: 'start', description: 'Klinika Boshqaruv Panelini ochish' }]
        })
      });
    }
    await fetch(`https://api.telegram.org/bot${token}/setChatMenuButton`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(chatId ? { chat_id: chatId } : {}),
        menu_button: {
          type: 'web_app',
          text: 'Boshqaruv Paneli',
          web_app: { url: getAdminMiniAppUrl() }
        }
      })
    });
  } catch {
    // ignore
  }
}

async function pollAdminBotLoop(token: string) {
  try {
    await fetch(`https://api.telegram.org/bot${token}/deleteWebhook?drop_pending_updates=false`);
    await configureAdminBotMenu(token);
  } catch {
    // ignore
  }

  while (isAdminBotPolling) {
    try {
      const url = `https://api.telegram.org/bot${token}/getUpdates?offset=${
        adminLastUpdateId + 1
      }&timeout=25&allowed_updates=${encodeURIComponent(JSON.stringify(['message']))}`;

      const res = await fetch(url);
      if (!res.ok) {
        await new Promise((r) => setTimeout(r, 3000));
        continue;
      }

      const data = (await res.json()) as { ok?: boolean; result?: any[] };
      if (!data.ok || !Array.isArray(data.result)) {
        await new Promise((r) => setTimeout(r, 2000));
        continue;
      }

      for (const update of data.result) {
        adminLastUpdateId = Math.max(adminLastUpdateId, update.update_id);
        const msg = update.message;
        if (!msg || !msg.chat) continue;
        if (!claimMessageOnce(processedAdminMessages, msg.chat.id, msg.message_id || update.update_id)) continue;

        const chatId = msg.chat.id;
        const firstName = msg.from?.first_name || '';
        const lastName = msg.from?.last_name || '';
        const fullName = `${firstName} ${lastName}`.trim() || 'Klinika Rahbari';
        const username = msg.from?.username ? `@${msg.from.username}` : '';

        // Register this clinic owner / doctor chat_id for real-time new patient booking alerts
        registerAdminChat(chatId, fullName, username);
        await configureAdminBotMenu(token, chatId);

        const rawText = typeof msg.text === 'string' ? msg.text.trim() : '';
        if (rawText === '/start' || rawText.startsWith('/start')) {
          const greetingHtml =
            `Assalomu alaykum, <b>${escapeTelegramHtml(fullName)}</b>!\n` +
            `📊 <b>Orzu Stom Clinic — Executive AI Copilot</b> faol.\n` +
            `• 🔔 Yangi qabullar haqida darhol shaxsiy xabarnoma olasiz\n` +
            `• 🤖 Savolingizni yozing (qisqa va aniq tahlil olasiz)`;
          await sendTelegramMessage(token, chatId, greetingHtml, getAdminWebAppInlineMarkup(), true);
          continue;
        }

        if (msg.voice && msg.voice.file_id) {
          await sendChatAction(token, chatId, 'typing');
          const base64Audio = await downloadTelegramVoiceAsBase64(token, msg.voice.file_id);
          const transcript = await transcribeAudioMessage(base64Audio || '', 'audio/ogg');
          const copilotRes = await processAdminCopilotMessage(chatId, transcript, fullName);
          await sendTelegramMessage(
            token,
            chatId,
            `🎙 *"${transcript}"*\n\n${copilotRes.reply}`,
            getAdminWebAppInlineMarkup(),
            false
          );
          continue;
        }

        if (rawText.length > 0 && !rawText.startsWith('/')) {
          await sendChatAction(token, chatId, 'typing');
          const copilotRes = await processAdminCopilotMessage(chatId, rawText, fullName);
          await sendTelegramMessage(token, chatId, copilotRes.reply, getAdminWebAppInlineMarkup(), false);
        }
      }
    } catch (err) {
      console.error('Admin Bot #2 polling error:', err);
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
}

export function startTelegramBotPolling() {
  // Prevent the AI Studio Web Preview server from simultaneously polling the live Telegram bots
  // while the production Python FastAPI server (`app/main.py` on Render) is actively polling them.
  if (process.env.ENABLE_NODE_TELEGRAM_POLLING !== 'true') {
    console.log('ℹ️ [Telegram Bots] Polling handled by primary Python FastAPI runtime (Render). Outgoing Direct Lead Alerts active.');
    return;
  }

  const patientToken = getPatientBotToken();
  if (patientToken && patientToken.length >= 20 && !isPatientBotPolling) {
    isPatientBotPolling = true;
    console.log('✅ [1-Bot: Patient Bot] (@dentai_1bot) live long-polling started.');
    pollPatientBotLoop(patientToken);
  }

  const adminToken = getAdminBotToken();
  if (adminToken && adminToken.length >= 20 && !isAdminBotPolling) {
    isAdminBotPolling = true;
    console.log('✅ [2-Bot: Clinic Admin & Doctor Bot] live long-polling started in parallel.');
    pollAdminBotLoop(adminToken);
  }
}
