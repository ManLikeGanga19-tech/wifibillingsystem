import { createContext, useContext } from 'react';
import { Phone } from 'lucide-react';

/**
 * The ISP's support contact, for a customer who can't get connected.
 *
 * Comes from the public branding call, which resolves the ISP from the router/host the
 * customer is on, so it is always THIS hotspot's ISP. A phone call, not WhatsApp or a web
 * link: a customer stuck behind the paywall has no internet, but they can always call.
 */
export interface SupportContact {
  phone: string;
  email: string;
}

export const SupportContext = createContext<SupportContact>({ phone: '', email: '' });

/** '0712345678' / '254712345678' / '+254 712 345 678' -> 'tel:+254712345678'. */
export function telHref(phone: string): string {
  const digits = phone.replace(/[^\d+]/g, '');
  if (digits.startsWith('+')) return `tel:${digits}`;
  if (digits.startsWith('254')) return `tel:+${digits}`;
  if (digits.startsWith('0') && digits.length === 10) return `tel:+254${digits.slice(1)}`;
  return `tel:${digits}`;
}

/** Display a Kenyan number the way people read it: 0712 345 678. Anything else as given. */
export function prettyPhone(phone: string): string {
  const d = phone.replace(/\D/g, '');
  const local = d.startsWith('254') && d.length === 12 ? `0${d.slice(3)}` : d;
  return local.length === 10 && local.startsWith('0')
    ? `${local.slice(0, 4)} ${local.slice(4, 7)} ${local.slice(7)}`
    : phone;
}

/**
 * "Trouble connecting? Call 0712 345 678" as a tap-to-call link. `prominent` renders it as a
 * full-width button for the screens where something has gone wrong.
 */
export function SupportLine({
  prompt = 'Trouble connecting?',
  prominent = false,
}: {
  prompt?: string;
  prominent?: boolean;
}) {
  const { phone, email } = useContext(SupportContext);
  if (!phone && !email) return null;
  if (!phone) {
    return (
      <p className="text-xs text-[#141414]/60 text-center">
        {prompt} Email <a className="font-bold underline" href={`mailto:${email}`}>{email}</a>
      </p>
    );
  }
  if (prominent) {
    return (
      <a
        href={telHref(phone)}
        className="w-full border border-[#141414] bg-white text-[#141414] font-bold py-3 flex items-center justify-center gap-2 active:bg-[#f0efec]"
      >
        <Phone className="h-4 w-4" /> Call support · {prettyPhone(phone)}
      </a>
    );
  }
  return (
    <p className="text-xs text-[#141414]/70 text-center">
      {prompt}{' '}
      <a className="font-bold underline underline-offset-2 whitespace-nowrap" href={telHref(phone)}>
        Call {prettyPhone(phone)}
      </a>
    </p>
  );
}
