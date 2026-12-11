import dotenv from 'dotenv';
import express from 'express';
import path from 'path';
import { createServer as createViteServer } from 'vite';
import {
  db,
  initDatabase,
  seedInitialData,
  getAllUsers,
  getRecentChatHistory,
  Clinic,
  Doctor,
  Service
} from './server/database.ts';
import { processPatientMessage, processAdminCopilotMessage, transcribeAudioMessage } from './server/ai_agent.ts';
import {
  runGhostedLeadsFollowUp,
  runPostVisitNpsSurveys,
  generateDailyMorningDoctorSchedules,
  generateDailyOwnerEveningReport
} from './server/reminders.ts';
import { submitNpsReview, executeSendClinicLocation } from './server/tools.ts';
import { startTelegramBotPolling } from './server/telegram_bot.ts';

dotenv.config();

async function startServer() {
  initDatabase();
  startTelegramBotPolling();

  const app = express();
  const PORT = 3000;

  app.use(express.json({ limit: '15mb' }));

  // 0. Health Check Endpoints for Render.com (/health & /api/health)
  app.get(['/health', '/api/health'], (_req, res) => {
    res.json({
      status: 'ok',
      service: 'DentAI Clinic Agent',
      database: 'sqlite_wal_active',
      registered_users: getAllUsers().length,
      port: PORT,
      telegram_bot: {
        running: Boolean(process.env.TELEGRAM_BOT_TOKEN),
        bot_username: '@dentai_1bot',
        mode: process.env.TELEGRAM_BOT_TOKEN ? 'polling' : 'missing_token',
        admin_bot_running: true,
        admin_mini_app_path: '/admin-app'
      }
    });
  });

  // 0.1 Users & 10-Message Chat History Endpoints
  app.get('/api/users', (_req, res) => {
    res.json({ users: getAllUsers() });
  });

  app.get('/api/history/:session_id', (req, res) => {
    const limit = Math.min(Math.max(Number(req.query.limit) || 10, 1), 50);
    res.json({
      session_id: req.params.session_id,
      limit,
      messages: getRecentChatHistory(req.params.session_id, limit)
    });
  });

  // 0.2 Telegram Mini App (B2B Klinika Boshqaruv Paneli) HTML & API Endpoints
  app.get('/admin-app', (_req, res) => {
    const adminHtmlPath = path.join(process.cwd(), 'templates', 'admin_app.html');
    res.sendFile(adminHtmlPath);
  });

  app.post('/api/admin/login', (req, res) => {
    try {
      const { login, password } = req.body || {};
      const expectedLogin = process.env.ADMIN_LOGIN || 'admin';
      const expectedPassword = process.env.ADMIN_PASSWORD || '';

      if (String(login || '').trim() === expectedLogin && String(password || '').trim() === expectedPassword) {
        const clinic = db.prepare('SELECT * FROM clinics WHERE id = 1').get() as unknown as Clinic;
        res.json({
          ok: true,
          token: 'dentai_b2b_session_active',
          clinic
        });
        return;
      }
      res.status(401).json({ ok: false, detail: "Login yoki parol noto'g'ri!" });
    } catch (error: any) {
      res.status(500).json({ ok: false, detail: error.message || 'Server error' });
    }
  });

  app.get('/api/admin/stats', (_req, res) => {
    try {
      const clinic = db.prepare('SELECT * FROM clinics WHERE id = 1').get() as unknown as Clinic;
      const leadsCount = (db.prepare('SELECT COUNT(*) AS cnt FROM leads').get() as { cnt: number }).cnt || 0;
      const usersCount = (db.prepare('SELECT COUNT(*) AS cnt FROM users').get() as { cnt: number }).cnt || 0;
      const totalInquiries = Math.max(leadsCount, usersCount);

      const todayLeads =
        (db.prepare("SELECT COUNT(*) AS cnt FROM leads WHERE date(last_active_at) = date('now')").get() as { cnt: number })
          .cnt || 0;
      const todayInquiries = todayLeads > 0 ? todayLeads : totalInquiries;

      const bookedAppointments =
        (db.prepare("SELECT COUNT(*) AS cnt FROM appointments WHERE status != 'cancelled'").get() as { cnt: number })
          .cnt || 0;

      let todayAppointments =
        (
          db
            .prepare(
              "SELECT COUNT(*) AS cnt FROM appointments WHERE status != 'cancelled' AND (appointment_date LIKE 'Bugun%' OR date(created_at) = date('now'))"
            )
            .get() as { cnt: number }
        ).cnt || 0;
      if (todayAppointments === 0 && bookedAppointments > 0) {
        todayAppointments = bookedAppointments;
      }

      const openEscalations =
        (db.prepare("SELECT COUNT(*) AS cnt FROM escalations WHERE status = 'open'").get() as { cnt: number }).cnt || 0;

      const pendingAppointments =
        (db.prepare("SELECT COUNT(*) AS cnt FROM appointments WHERE status = 'booked'").get() as { cnt: number }).cnt || 0;

      const attendedAppointments =
        (db.prepare("SELECT COUNT(*) AS cnt FROM appointments WHERE status = 'attended'").get() as { cnt: number }).cnt || 0;

      const noShowAppointments =
        (db.prepare("SELECT COUNT(*) AS cnt FROM appointments WHERE status IN ('no_show', 'cancelled')").get() as { cnt: number }).cnt || 0;

      const conversionRate = totalInquiries > 0 ? Math.round((bookedAppointments / totalInquiries) * 100) : 0;
      const estimatedRevenueUzs = (pendingAppointments + attendedAppointments) * 650000;

      res.json({
        today_inquiries: todayInquiries,
        total_inquiries: totalInquiries,
        booked_appointments: bookedAppointments,
        today_appointments: todayAppointments,
        pending_appointments: pendingAppointments,
        attended_appointments: attendedAppointments,
        no_show_appointments: noShowAppointments,
        conversion_rate: conversionRate,
        open_escalations: openEscalations,
        estimated_revenue_uzs: estimatedRevenueUzs,
        clinic
      });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Error loading admin stats' });
    }
  });

  app.get('/api/admin/appointments', (_req, res) => {
    try {
      const appointments = db.prepare('SELECT * FROM appointments ORDER BY id DESC').all();
      const doctors = db.prepare('SELECT * FROM doctors WHERE clinic_id = 1 ORDER BY id ASC').all();
      res.json({ appointments, doctors });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Error loading appointments' });
    }
  });

  app.patch('/api/admin/appointments/:id', (req, res) => {
    try {
      const apptId = Number(req.params.id);
      const existing = db.prepare('SELECT * FROM appointments WHERE id = ?').get(apptId) as any;
      if (!existing) {
        res.status(404).json({ detail: 'Qabul yozuvi topilmadi' });
        return;
      }
      const newStatus = String(req.body?.status || existing.status || 'booked').trim();
      const newDate = String(req.body?.appointment_date || existing.appointment_date || '').trim();
      const newTime = String(req.body?.appointment_time || existing.appointment_time || '').trim();
      const newDoc = String(req.body?.doctor_name || existing.doctor_name || '').trim();
      const newNotes = req.body?.notes !== undefined ? String(req.body.notes) : (existing.notes || '');

      db.prepare(`
        UPDATE appointments
        SET status = ?, appointment_date = ?, appointment_time = ?, doctor_name = ?, notes = ?
        WHERE id = ?
      `).run(newStatus, newDate, newTime, newDoc, newNotes, apptId);

      const updated = db.prepare('SELECT * FROM appointments WHERE id = ?').get(apptId);
      res.json({ ok: true, appointment: updated });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Error updating appointment' });
    }
  });

  app.post('/api/admin/reminders/run', (_req, res) => {
    try {
      const booked = db.prepare("SELECT * FROM appointments WHERE status = 'booked'").all() as any[];
      const now = new Date().toISOString();
      for (const a of booked) {
        db.prepare(`
          INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
          VALUES ('Eskiz.uz SMS + Telegram Reminder', 'pre_appointment_1_2h', ?, 200, ?)
        `).run(JSON.stringify({ id: a.id, patient_name: a.patient_name, phone: a.patient_phone, time: a.appointment_time }), now);
      }
      res.json({ ok: true, count: booked.length, reminders: booked });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Error running reminders' });
    }
  });

  // Meta (Instagram / Facebook) Webhook Verification & Event Receiver
  app.get('/webhook', (req, res) => {
    const mode = req.query['hub.mode'];
    const token = req.query['hub.verify_token'];
    const challenge = req.query['hub.challenge'];
    const expectedToken = process.env.VERIFY_TOKEN || 'dentai_meta_verify_2026';

    if (mode === 'subscribe' && token && token === expectedToken && challenge !== undefined) {
      res.status(200).type('text/plain').send(String(challenge));
      return;
    }
    res.status(403).json({ detail: 'Verification failed' });
  });

  app.post('/webhook', async (req, res) => {
    try {
      const payload = req.body || {};
      const now = new Date().toISOString();
      const responses: Array<{ sender_id: string; user_message: string; reply: string }> = [];
      const entries = Array.isArray(payload.entry) ? payload.entry : [];
      for (const entry of entries) {
        const messagingList = Array.isArray(entry?.messaging) ? entry.messaging : [];
        for (const messagingEvent of messagingList) {
          const messageObj = messagingEvent?.message || {};
          if (messageObj.is_echo) continue;
          const senderId = String(messagingEvent?.sender?.id || '').trim();
          const userMessage = String(messageObj.text || '').trim();
          if (senderId && userMessage) {
            const sessionId = senderId.startsWith('ig_') ? senderId : `ig_${senderId}`;
            const result = await processPatientMessage(sessionId, userMessage, 'web_demo', false);
            responses.push({ sender_id: senderId, user_message: userMessage, reply: result.reply });
          }
        }
      }
      db.prepare(`
        INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
        VALUES ('TelegramAdmin', 'incoming_instagram_message', ?, 200, ?)
      `).run(JSON.stringify({ payload, responses }), now);
      res.status(200).json({ status: 'EVENT_RECEIVED', processed_count: responses.length, responses });
      return;
    } catch (err) {
      console.error('Meta webhook log error:', err);
    }
    res.status(200).json({ status: 'EVENT_RECEIVED' });
  });


  app.get('/api/admin/services', (_req, res) => {
    try {
      const services = db.prepare('SELECT * FROM services WHERE clinic_id = 1 ORDER BY id ASC').all();
      res.json({ services });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Error loading services' });
    }
  });

  app.put('/api/admin/services/:id', (req, res) => {
    try {
      const serviceId = Number(req.params.id);
      const { starting_price_uzs, name_uz, category } = req.body || {};
      if (name_uz && category) {
        db.prepare('UPDATE services SET starting_price_uzs = ?, name_uz = ?, category = ? WHERE id = ?').run(
          Number(starting_price_uzs),
          name_uz,
          category,
          serviceId
        );
      } else {
        db.prepare('UPDATE services SET starting_price_uzs = ? WHERE id = ?').run(
          Number(starting_price_uzs),
          serviceId
        );
      }
      res.json({ status: 'updated', id: serviceId, starting_price_uzs: Number(starting_price_uzs) });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Error updating service price' });
    }
  });

  app.post('/api/admin/copilot', async (req, res) => {
    try {
      const { chat_id = 'admin_web', message, admin_name = 'Klinika Rahbari' } = req.body || {};
      if (!message || typeof message !== 'string') {
        res.status(400).json({ error: 'Message is required' });
        return;
      }
      const result = await processAdminCopilotMessage(chat_id, message, admin_name);
      res.json(result);
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Admin copilot error' });
    }
  });

  // 1. Get complete Dashboard state
  app.get('/api/dashboard', (req, res) => {
    try {
      const sessionId = (req.query.session_id as string) || 'web_demo_main';
      const clinic = db.prepare('SELECT * FROM clinics WHERE id = 1').get() as unknown as Clinic;
      const doctors = db.prepare('SELECT * FROM doctors WHERE clinic_id = 1 ORDER BY id ASC').all() as unknown as Doctor[];
      const services = db.prepare('SELECT * FROM services WHERE clinic_id = 1 ORDER BY id ASC').all() as unknown as Service[];
      const appointments = db.prepare('SELECT * FROM appointments ORDER BY id DESC').all();
      const leads = db.prepare('SELECT * FROM leads ORDER BY id DESC').all();
      const escalations = db.prepare('SELECT * FROM escalations ORDER BY id DESC').all();
      const scheduledTasks = db.prepare('SELECT * FROM scheduled_tasks ORDER BY id DESC LIMIT 30').all();
      const npsReviews = db.prepare('SELECT * FROM nps_reviews ORDER BY id DESC LIMIT 30').all();
      const webhookLogs = db.prepare('SELECT * FROM webhook_logs ORDER BY id DESC LIMIT 25').all();
      const chatMessages = db
        .prepare('SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC')
        .all(sessionId);

      res.json({
        clinic,
        users: getAllUsers(),
        doctors,
        services,
        appointments,
        leads,
        escalations,
        scheduledTasks,
        npsReviews,
        webhookLogs,
        chatMessages,
        doctorReports: generateDailyMorningDoctorSchedules(),
        ownerReport: generateDailyOwnerEveningReport()
      });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Server error loading dashboard' });
    }
  });

  // 2. Patient Chat Simulator Endpoint
  app.post('/api/chat', async (req, res) => {
    try {
      const { session_id = 'web_demo_main', message, channel = 'web_demo' } = req.body;
      if (!message || typeof message !== 'string') {
        res.status(400).json({ error: 'Message is required' });
        return;
      }
      const result = await processPatientMessage(session_id, message, channel, false);
      res.json(result);
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Chat processing error' });
    }
  });

  // 3. Voice Message Transcription + AI Agent Flow
  app.post('/api/voice', async (req, res) => {
    try {
      const { session_id = 'web_demo_main', audio_base64, mime_type = 'audio/ogg', preset_transcript } = req.body;
      let transcript = String(preset_transcript || '').trim();
      if (!transcript) {
        transcript = (await transcribeAudioMessage(audio_base64 || '', mime_type)).trim();
      }
      if (!transcript) {
        res.json({
          transcript: '',
          reply: 'Ovozingiz unchalik aniq eshitilmadi, iltimos, qayta yozib yuboring yoki yozma shaklda bildiring.',
          language: 'uz_lat',
          toolCalls: [],
          mode: 'fallback'
        });
        return;
      }
      const result = await processPatientMessage(session_id, transcript, 'voice', true);
      res.json({
        transcript,
        ...result
      });
    } catch (error: any) {
      res.status(500).json({ error: error.message || 'Voice processing error' });
    }
  });

  // 4. Clear / Reset Chat Session
  app.post('/api/chat/reset', (req, res) => {
    try {
      const { session_id = 'web_demo_main' } = req.body;
      db.prepare('DELETE FROM chat_messages WHERE session_id = ?').run(session_id);
      res.json({ status: 'cleared' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 5. Update Clinic Knowledge Base
  app.put('/api/clinic', (req, res) => {
    try {
      const { name, address, landmark, working_hours, phone, installment_info, warranty_info, telegram_bot_username } = req.body;
      db.prepare(`
        UPDATE clinics
        SET name = ?, address = ?, landmark = ?, working_hours = ?, phone = ?, installment_info = ?, warranty_info = ?, telegram_bot_username = ?
        WHERE id = 1
      `).run(name, address, landmark, working_hours, phone, installment_info, warranty_info, telegram_bot_username || '@OrzuStomBot');
      res.json({ status: 'updated' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 6. Add or Update Service
  app.post('/api/services', (req, res) => {
    try {
      const { id, category, name_uz, name_ru, starting_price_uzs, duration_min, warranty, description_uz } = req.body;
      if (id) {
        db.prepare(`
          UPDATE services
          SET category = ?, name_uz = ?, name_ru = ?, starting_price_uzs = ?, duration_min = ?, warranty = ?, description_uz = ?
          WHERE id = ?
        `).run(category, name_uz, name_ru, Number(starting_price_uzs), Number(duration_min), warranty, description_uz, Number(id));
      } else {
        db.prepare(`
          INSERT INTO services (clinic_id, category, name_uz, name_ru, starting_price_uzs, duration_min, warranty, description_uz)
          VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        `).run(category, name_uz, name_ru, Number(starting_price_uzs), Number(duration_min || 45), warranty || '3 yil kafolat', description_uz || '');
      }
      res.json({ status: 'saved' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  app.delete('/api/services/:id', (req, res) => {
    try {
      db.prepare('DELETE FROM services WHERE id = ?').run(Number(req.params.id));
      res.json({ status: 'deleted' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 7. Add or Update Doctor
  app.post('/api/doctors', (req, res) => {
    try {
      const { id, name, specialty_uz, specialty_ru, experience_years, work_days, available_slots } = req.body;
      const slotsStr = typeof available_slots === 'string' ? available_slots : JSON.stringify(available_slots || ['09:30', '11:00', '15:00']);
      if (id) {
        db.prepare(`
          UPDATE doctors
          SET name = ?, specialty_uz = ?, specialty_ru = ?, experience_years = ?, work_days = ?, available_slots = ?
          WHERE id = ?
        `).run(name, specialty_uz, specialty_ru, Number(experience_years), work_days, slotsStr, Number(id));
      } else {
        db.prepare(`
          INSERT INTO doctors (clinic_id, name, specialty_uz, specialty_ru, experience_years, work_days, available_slots)
          VALUES (1, ?, ?, ?, ?, ?, ?)
        `).run(name, specialty_uz, specialty_ru || specialty_uz, Number(experience_years || 5), work_days || 'Dushanba - Shanba', slotsStr);
      }
      res.json({ status: 'saved' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 8. Update Appointment Status
  app.patch('/api/appointments/:id', (req, res) => {
    try {
      const { status } = req.body;
      db.prepare('UPDATE appointments SET status = ? WHERE id = ?').run(status, Number(req.params.id));
      res.json({ status: 'updated' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 9. Resolve Escalation
  app.patch('/api/escalations/:id', (req, res) => {
    try {
      const { status } = req.body;
      db.prepare('UPDATE escalations SET status = ? WHERE id = ?').run(status || 'resolved', Number(req.params.id));
      res.json({ status: 'resolved' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 10. Trigger 3-hour Dropped Leads Follow-Up
  app.post('/api/reminders/followup', (req, res) => {
    try {
      const { session_id } = req.body;
      const result = runGhostedLeadsFollowUp(session_id);
      res.json(result);
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 10b. Trigger Post-Visit 1-5 Star NPS Survey & Submit Rating
  app.post('/api/nps/survey', (req, res) => {
    try {
      const { appointment_id } = req.body || {};
      const result = runPostVisitNpsSurveys(appointment_id ? Number(appointment_id) : undefined);
      res.json(result);
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  app.post('/api/nps/submit', (req, res) => {
    try {
      const {
        appointment_id = 1,
        patient_name = 'Hurmatli mijoz',
        rating = 5,
        feedback = '',
        user_id = 'web_demo_main',
        channel = 'telegram'
      } = req.body || {};
      const result = submitNpsReview({
        appointment_id: String(appointment_id),
        patient_name: String(patient_name),
        rating: Number(rating),
        feedback: String(feedback),
        user_id: String(user_id),
        channel: String(channel)
      });
      res.json(result);
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  app.post('/api/location/send', (req, res) => {
    try {
      const { channel = 'telegram', user_id = 'web_demo_main' } = req.body || {};
      const result = executeSendClinicLocation({ channel: String(channel), user_id: String(user_id) });
      res.json(result);
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  // 11. Reset Database to Default Orzu Stom Clinic Seed Data
  app.post('/api/seed/reset', (_req, res) => {
    try {
      seedInitialData(true);
      res.json({ status: 'reset_complete' });
    } catch (error: any) {
      res.status(500).json({ error: error.message });
    }
  });

  if (process.env.NODE_ENV !== 'production') {
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa'
    });
    app.use(vite.middlewares);
  } else {
    const distPath = path.join(process.cwd(), 'dist');
    app.use(express.static(distPath));
    app.get('*', (_req, res) => {
      res.sendFile(path.join(distPath, 'index.html'));
    });
  }

  app.listen(PORT, '0.0.0.0', () => {
    console.log(`DentAI Clinic Agent Server running on http://localhost:${PORT}`);
  });
}

process.on('uncaughtException', (err) => {
  console.error('Uncaught exception in server.ts:', err);
});

process.on('unhandledRejection', (reason) => {
  console.error('Unhandled rejection in server.ts:', reason);
});

startServer().catch((err) => {
  console.error('Failed to start DentAI server:', err);
});

