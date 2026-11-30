/* Field validation ported 1:1 from frontend/js/common.js so both frontends show the same messages.
   Each Angular validator returns { msg: "<message>" } when the value is invalid. */
import { AbstractControl, ValidationErrors, ValidatorFn } from '@angular/forms';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const PHONE_RE = /^\+?[0-9\s().-]+$/;

export function nameMessage(raw: string): string {
  const v = raw.trim();
  if (!v) return 'Enter your name.';
  if (v.length < 2) return 'Name must be at least 2 characters.';
  if (v.length > 120) return 'Name must be 120 characters or fewer.';
  if (!/\p{L}/u.test(v)) return 'Name must contain letters.';
  return '';
}

export function phoneMessage(raw: string): string {
  const v = raw.trim();
  if (!v) return 'Enter your phone number.';
  if (/^[0-9\s().+-]+$/.test(v) && v.lastIndexOf('+') > 0) return 'The + sign is allowed only at the start of the number.';
  if (!PHONE_RE.test(v)) return 'Use digits only (spaces, ( ) - and a leading + are OK).';
  const d = v.replace(/\D/g, '');
  const northAmerican = !v.startsWith('+') || d.startsWith('1');
  if (northAmerican && !(d.length === 10 && !v.startsWith('+')) && !(d.length === 11 && d.startsWith('1')))
    return 'Enter the full 10-digit number, e.g. (416) 555-0123. For other countries start with +.';
  if (d.length < 7) return 'Phone number is too short – enter at least 7 digits.';
  if (d.length > 15) return 'Phone number is too long – enter at most 15 digits.';
  return '';
}

export function emailMessage(raw: string): string {
  const v = raw.trim();
  if (!v) return 'Enter your email address.';
  if (/\s/.test(v)) return 'Email address cannot contain spaces.';
  if ((v.match(/@/g) || []).length !== 1) return 'Email address must contain a single @ sign.';
  const [local, domain] = v.split('@');
  if (!local) return 'Enter the part before the @, e.g. you@company.com.';
  if (!domain) return 'Enter the domain after the @, e.g. you@company.com.';
  if (v.length > 254 || local.length > 64) return 'Email address is too long.';
  if (local.startsWith('.') || local.endsWith('.') || v.includes('..')) return 'Email address has misplaced dots.';
  if (!EMAIL_RE.test(v) || !/^[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$/i.test(domain))
    return 'Enter a valid email address, for example you@company.com.';
  return '';
}

/** Parse a website address. Returns { host } or { error } (same rules as frontend/js/common.js). */
export function parseWebsite(raw: string, label = 'Website URL'): { host?: string; error?: string } {
  const v = raw.trim();
  if (!v) return { error: label === 'Website URL' ? 'Enter the website URL.' : `Enter the ${label.toLowerCase()}.` };
  if (/\s/.test(v)) return { error: `${label} cannot contain spaces.` };
  if (v.length > 2048) return { error: `${label} is too long.` };
  const scheme = v.match(/^([a-z][a-z0-9+.-]*):\/\//i);
  if (scheme && !['http', 'https'].includes(scheme[1].toLowerCase())) return { error: 'Only http:// and https:// addresses are allowed.' };
  let u: URL;
  try { u = new URL(scheme ? v : 'https://' + v); } catch { return { error: 'Enter a valid address, for example https://www.example.com.' }; }
  if (u.username || u.password) return { error: `${label} must not contain a username or password.` };
  const host = u.hostname.toLowerCase();
  if (!/^[a-z0-9.-]+$/.test(host) || host.startsWith('.') || host.endsWith('.') || host.includes('..'))
    return { error: 'Enter a valid address, for example https://www.example.com.' };
  if (!/\.[a-z]{2,}$/.test(host)) return { error: 'The address must include a domain ending, e.g. .com or .ca.' };
  return { host };
}

export function websiteMessage(raw: string): string {
  return parseWebsite(raw).error ?? '';
}

/** Main domain of a host: www.example.com -> example.com */
export const baseDomain = (host: string) => host.replace(/^www\./, '');

/** Subdomain check (ported from multisubdomaincode/frontend/js/common.js validateSubdomain).
 *  `others` = hosts entered in earlier rows, so only the later copy of a duplicate is flagged. */
export function subdomainMessage(raw: string, mainRaw: string, others: string[] = []): string {
  const main = parseWebsite(mainRaw);
  if (main.error) return 'Enter a valid main website URL first.';
  const sub = parseWebsite(raw, 'Subdomain');
  if (sub.error) return sub.error;
  const base = baseDomain(main.host!);
  if (sub.host === main.host || sub.host === base || sub.host === 'www.' + base)
    return `This is the main website – enter a subdomain such as blog.${base}.`;
  if (!sub.host!.endsWith('.' + base)) return `${sub.host} does not belong to the main domain ${base}.`;
  if (others.includes(sub.host!)) return 'This subdomain has already been added.';
  return '';
}

/** Wraps a message function as an Angular validator. */
export function messageValidator(fn: (raw: string) => string): ValidatorFn {
  return (c: AbstractControl): ValidationErrors | null => {
    const msg = fn(String(c.value ?? ''));
    return msg ? { msg } : null;
  };
}

/** Phone mask: (416) 555-0123, 1 (416) 555-0123, +44 207 946 0958 … (max 15 digits). */
export function formatPhone(raw: string): string {
  const intl = raw.trim().startsWith('+');
  let d = raw.replace(/\D/g, '');
  const nanp = (x: string) => {
    if (x.length <= 3) return x.length ? `(${x}` : '';
    if (x.length <= 6) return `(${x.slice(0, 3)}) ${x.slice(3)}`;
    return `(${x.slice(0, 3)}) ${x.slice(3, 6)}-${x.slice(6, 10)}`;
  };
  const groups = (x: string) => (x.match(/\d{1,3}/g) || []).join(' ').replace(/ (\d{3}) (\d)$/, ' $1$2');
  if (intl) {
    d = d.slice(0, 15);
    if (!d) return '+';
    if (d[0] === '1') return d.length === 1 ? '+1' : `+1 ${nanp(d.slice(1, 11))}`;
    const ccLen = d[0] === '7' ? 1 : 2;
    const cc = d.slice(0, ccLen), rest = d.slice(ccLen);
    return rest ? `+${cc} ${groups(rest)}` : `+${cc}`;
  }
  if (d.length > 10 && d[0] === '1') return `1 ${nanp(d.slice(1, 11))}`;
  return nanp(d.slice(0, 10));
}

/** New password rules (same as the backend): 8–128 characters with a letter and a number. */
export function newPasswordMessage(raw: string): string {
  if (!raw) return 'Enter a new password.';
  if (raw.length < 8) return 'Use at least 8 characters.';
  if (raw.length > 128) return 'Use at most 128 characters.';
  if (!/[A-Za-z]/.test(raw) || !/\d/.test(raw)) return 'Use at least one letter and one number.';
  return '';
}
