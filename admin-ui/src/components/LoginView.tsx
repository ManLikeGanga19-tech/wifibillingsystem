import { useEffect, useState, type FormEvent } from 'react';
import { Wifi, Lock, Loader2, Building2, CheckCircle2, Eye, EyeOff, Mail, KeyRound } from 'lucide-react';
import { login, signup, ApiError, requestPasswordReset, confirmPasswordReset } from '../api/client';

const inputCls =
  'w-full border border-[#141414] p-2.5 pr-10 text-sm font-mono outline-none focus:bg-[#f8f8f6]';

/**
 * Password box with a show/hide toggle. Typing a password blind is where most failed
 * logins come from, so let people confirm what they typed — the eye button flips the
 * field between masked and plain text without ever leaving the page.
 */
function PasswordField({
  value,
  onChange,
  autoComplete,
  minLength,
}: {
  value: string;
  onChange: (v: string) => void;
  autoComplete: string;
  minLength?: number;
}) {
  const [show, setShow] = useState(false);
  return (
    <div className="relative">
      <input
        type={show ? 'text' : 'password'}
        required
        minLength={minLength}
        autoComplete={autoComplete}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className={inputCls}
      />
      <button
        type="button"
        onClick={() => setShow((s) => !s)}
        // tabIndex -1 so Tab goes straight from password to the submit button, not the eye
        tabIndex={-1}
        aria-label={show ? 'Hide password' : 'Show password'}
        title={show ? 'Hide password' : 'Show password'}
        className="absolute inset-y-0 right-0 px-2.5 flex items-center text-[#141414]/50 hover:text-[#141414] cursor-pointer"
      >
        {show ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
      </button>
    </div>
  );
}

export default function LoginView({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [mode, setMode] = useState<
    'login' | 'signup' | 'signup-done' | 'forgot' | 'forgot-sent' | 'reset' | 'reset-done'
  >('login');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // A reset link lands here as /#reset=<token>. The token rides in the #fragment so it is
  // never sent to a server or leaked in a Referer; take it, then wipe it from the address
  // bar so it isn't left in history or on screen.
  const [resetToken, setResetToken] = useState('');
  const [newPassword, setNewPassword] = useState('');
  useEffect(() => {
    const m = window.location.hash.match(/^#reset=(.+)$/);
    if (m) {
      setResetToken(decodeURIComponent(m[1]));
      setMode('reset');
      window.history.replaceState(null, '', window.location.pathname + window.location.search);
    }
  }, []);

  // login fields
  const [phone, setPhone] = useState('');
  const [password, setPassword] = useState('');

  // signup fields
  const [form, setForm] = useState({
    business_name: '',
    owner_name: '',
    phone: '',
    email: '',
    password: '',
  });

  const doLogin = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      // Send it as typed. Stripping non-digits used to be safe when this box only
      // took a phone number; it would now shred an email address into nothing. The
      // server canonicalises either identifier.
      await login(phone.trim(), password);
      onLoggedIn();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Login failed');
      setBusy(false);
    }
  };

  const doForgot = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      setNotice(await requestPasswordReset(phone.trim()));
      setMode('forgot-sent');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not send the link');
    } finally {
      setBusy(false);
    }
  };

  const doReset = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      setNotice(await confirmPasswordReset(resetToken, newPassword));
      setResetToken('');
      setNewPassword('');
      setPassword('');
      setMode('reset-done');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reset the password');
    } finally {
      setBusy(false);
    }
  };

  const doSignup = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await signup(form);
      setMode('signup-done');
    } catch (err) {
      if (err instanceof ApiError && typeof err.body === 'object' && err.body) {
        const fields = Object.entries(err.body as Record<string, unknown>)
          .map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(' ') : String(v)}`)
          .join(' · ');
        setError(fields || err.message);
      } else {
        setError(err instanceof Error ? err.message : 'Signup failed');
      }
    } finally {
      setBusy(false);
    }
  };

  const input = 'w-full border border-[#141414] p-2.5 text-sm font-mono outline-none focus:bg-[#f8f8f6]';
  const label = 'text-xs font-bold font-mono uppercase text-[#141414]/60 block mb-1';

  return (
    <div className="min-h-screen w-full bg-[#E4E3E0] text-[#141414] flex items-center justify-center p-4 font-sans">
      <div className="w-full max-w-sm bg-white border border-[#141414] p-6 space-y-5">
        <div className="flex items-center gap-2.5">
          <div className="w-9 h-9 bg-[#141414] flex items-center justify-center">
            <Wifi className="h-5 w-5 text-[#E4E3E0]" />
          </div>
          <div>
            <h1 className="font-bold text-lg font-mono tracking-tighter uppercase leading-none">WIFI.OS</h1>
            <p className="text-xs text-[#141414]/60 font-mono">
              {mode === 'login' || mode === 'reset-done'
                ? 'Operator Console — Sign in'
                : mode === 'forgot' || mode === 'forgot-sent' || mode === 'reset'
                  ? 'Reset your password'
                  : 'Register your ISP'}
            </p>
          </div>
        </div>

        {mode === 'forgot' ? (
          <form onSubmit={doForgot} className="space-y-4">
            <p className="text-xs text-[#141414]/70 leading-relaxed">
              Enter the phone or email you sign in with. We'll email a link to the address on
              your account; it works once, for 30 minutes.
            </p>
            <div>
              <label className={label}>Phone or Email</label>
              <input type="text" autoComplete="username" autoFocus required value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="07XX… or you@company.co.ke" className={input} />
            </div>
            {error && <p className="text-xs text-[#B22222] font-mono">{error}</p>}
            <button type="submit" disabled={busy} className="w-full bg-[#141414] disabled:opacity-40 text-[#E4E3E0] font-bold font-mono uppercase py-3 flex items-center justify-center gap-2 hover:bg-[#228B22] transition cursor-pointer">
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Mail className="h-4 w-4" />}
              {busy ? 'Sending…' : 'Email me a reset link'}
            </button>
            <p className="text-[11px] font-mono text-center text-[#141414]/60 leading-relaxed">
              No email on your account? Ask your ISP owner to reset it from Staff, or contact
              WIFI.OS support.
            </p>
            <p className="text-xs font-mono text-center">
              <button type="button" onClick={() => { setMode('login'); setError(''); }} className="underline font-bold cursor-pointer">
                Back to sign in
              </button>
            </p>
          </form>
        ) : mode === 'forgot-sent' ? (
          <div className="text-center space-y-3 py-4">
            <Mail className="h-10 w-10 text-[#228B22] mx-auto" />
            <p className="text-xs text-[#141414]/70 leading-relaxed">{notice}</p>
            <button onClick={() => setMode('login')} className="text-xs font-mono underline cursor-pointer">
              Back to sign in
            </button>
          </div>
        ) : mode === 'reset' ? (
          <form onSubmit={doReset} className="space-y-4">
            <p className="text-xs text-[#141414]/70 leading-relaxed">
              Choose a new password. Every device signed in to your account will be signed out.
            </p>
            <div>
              <label className={label}>New password</label>
              <PasswordField value={newPassword} onChange={setNewPassword} autoComplete="new-password" minLength={8} />
            </div>
            {error && <p className="text-xs text-[#B22222] font-mono leading-snug">{error}</p>}
            <button type="submit" disabled={busy} className="w-full bg-[#141414] disabled:opacity-40 text-[#E4E3E0] font-bold font-mono uppercase py-3 flex items-center justify-center gap-2 hover:bg-[#228B22] transition cursor-pointer">
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <KeyRound className="h-4 w-4" />}
              {busy ? 'Saving…' : 'Set new password'}
            </button>
            <p className="text-xs font-mono text-center">
              <button type="button" onClick={() => { setMode('forgot'); setError(''); }} className="underline cursor-pointer">
                Link expired? Send a new one
              </button>
            </p>
          </form>
        ) : mode === 'signup-done' ? (
          <div className="text-center space-y-3 py-4">
            <CheckCircle2 className="h-10 w-10 text-[#228B22] mx-auto" />
            <p className="text-sm font-bold">Application received!</p>
            <p className="text-xs text-[#141414]/70 leading-relaxed">
              Your ISP account is pending approval by the platform. You will be able to
              sign in once it is approved.
            </p>
            <button onClick={() => setMode('login')} className="text-xs font-mono underline cursor-pointer">
              Back to sign in
            </button>
          </div>
        ) : mode === 'login' || mode === 'reset-done' ? (
          <form onSubmit={doLogin} className="space-y-4">
            {mode === 'reset-done' && (
              <p className="text-xs text-[#228B22] font-mono flex items-center gap-1.5">
                <CheckCircle2 className="h-4 w-4 shrink-0" /> {notice}
              </p>
            )}
            <div>
              <label className={label}>Phone or Email</label>
              <input type="text" autoComplete="username" autoFocus required value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="07XX… or you@company.co.ke" className={input} />
            </div>
            <div>
              <label className={label}>Password</label>
              <PasswordField value={password} onChange={setPassword} autoComplete="current-password" />
              <button type="button" onClick={() => { setMode('forgot'); setError(''); }} className="mt-1.5 text-[11px] font-mono underline text-[#141414]/60 hover:text-[#141414] cursor-pointer">
                Forgot password?
              </button>
            </div>
            {error && <p className="text-xs text-[#B22222] font-mono">{error}</p>}
            <button type="submit" disabled={busy} className="w-full bg-[#141414] disabled:opacity-40 text-[#E4E3E0] font-bold font-mono uppercase py-3 flex items-center justify-center gap-2 hover:bg-[#228B22] transition cursor-pointer">
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Lock className="h-4 w-4" />}
              {busy ? 'Signing in…' : 'Sign in'}
            </button>
            <p className="text-xs font-mono text-center text-[#141414]/60">
              New ISP?{' '}
              <button type="button" onClick={() => { setMode('signup'); setError(''); }} className="underline font-bold cursor-pointer">
                Register your business
              </button>
            </p>
          </form>
        ) : (
          <form onSubmit={doSignup} className="space-y-3">
            <div>
              <label className={label}>Business Name</label>
              <input required value={form.business_name} onChange={(e) => setForm({ ...form, business_name: e.target.value })} placeholder="e.g. Mtandao Wireless" className={input} />
              {form.business_name && (
                <p className="text-[11px] font-mono text-[#141414]/50 mt-1">
                  Your console: <b>{form.business_name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')}</b>.wifios.co.ke
                </p>
              )}
            </div>
            <div>
              <label className={label}>Your Name</label>
              <input required value={form.owner_name} onChange={(e) => setForm({ ...form, owner_name: e.target.value })} className={input} />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className={label}>Phone (login)</label>
                <input type="tel" required value={form.phone} onChange={(e) => setForm({ ...form, phone: e.target.value })} placeholder="07XX…" className={input} />
              </div>
              <div>
                <label className={label}>Password</label>
                <PasswordField value={form.password} onChange={(v) => setForm({ ...form, password: v })} autoComplete="new-password" minLength={8} />
              </div>
            </div>
            <div>
              <label className={label}>Email</label>
              <input type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} className={input} />
            </div>
            {error && <p className="text-xs text-[#B22222] font-mono leading-snug">{error}</p>}
            <button type="submit" disabled={busy} className="w-full bg-[#228B22] disabled:opacity-40 text-white font-bold font-mono uppercase py-3 flex items-center justify-center gap-2 hover:opacity-90 transition cursor-pointer">
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Building2 className="h-4 w-4" />}
              {busy ? 'Submitting…' : 'Apply for an account'}
            </button>
            <p className="text-xs font-mono text-center text-[#141414]/60">
              Already registered?{' '}
              <button type="button" onClick={() => { setMode('login'); setError(''); }} className="underline font-bold cursor-pointer">
                Sign in
              </button>
            </p>
          </form>
        )}
      </div>
    </div>
  );
}
