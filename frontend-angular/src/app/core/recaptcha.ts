/* Loads Google reCAPTCHA v2 (explicit rendering) once and resolves with window.grecaptcha. */

export interface Grecaptcha {
  render(el: HTMLElement, options: Record<string, unknown>): number;
  reset(id?: number): void;
  getResponse(id?: number): string;
}

let loading: Promise<Grecaptcha> | null = null;

export function loadRecaptcha(timeoutMs = 15000): Promise<Grecaptcha> {
  const w = window as unknown as { grecaptcha?: Grecaptcha & { render?: unknown }; aodaRecaptchaLoaded?: () => void };
  if (w.grecaptcha?.render) return Promise.resolve(w.grecaptcha);
  loading ??= new Promise<Grecaptcha>((resolve, reject) => {
    const timer = setTimeout(() => { loading = null; reject(new Error('reCAPTCHA timeout')); }, timeoutMs);
    w.aodaRecaptchaLoaded = () => { clearTimeout(timer); resolve(w.grecaptcha!); };
    const s = document.createElement('script');
    s.id = 'recaptcha-script';
    s.async = true;
    s.defer = true;
    s.src = 'https://www.google.com/recaptcha/api.js?onload=aodaRecaptchaLoaded&render=explicit';
    s.onerror = () => { clearTimeout(timer); loading = null; s.remove(); reject(new Error('reCAPTCHA failed to load')); };
    document.head.append(s);
  });
  return loading;
}
