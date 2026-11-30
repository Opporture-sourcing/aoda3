import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { App } from './app';
import { routes } from './app.routes';
import { customRange, presetRange, rangeDays, rangeLabel, rangeParams, rangeSpan } from './core/date-range';
import { emailMessage, formatPhone, phoneMessage, subdomainMessage, websiteMessage } from './core/validators';

describe('App', () => {
  it('creates the root component', async () => {
    await TestBed.configureTestingModule({ imports: [App], providers: [provideRouter(routes)] }).compileComponents();
    expect(TestBed.createComponent(App).componentInstance).toBeTruthy();
  });
});

describe('validators (same messages as frontend/js/common.js)', () => {
  it('email', () => {
    expect(emailMessage('')).toBe('Enter your email address.');
    expect(emailMessage('a@@b.com')).toBe('Email address must contain a single @ sign.');
    expect(emailMessage('you@company.com')).toBe('');
  });
  it('website', () => {
    expect(websiteMessage('ftp://x.com')).toBe('Only http:// and https:// addresses are allowed.');
    expect(websiteMessage('localhost')).toBe('The address must include a domain ending, e.g. .com or .ca.');
    expect(websiteMessage('www.example.com')).toBe('');
  });
  it('phone + mask', () => {
    expect(formatPhone('4165550123')).toBe('(416) 555-0123');
    expect(phoneMessage('(416) 555-0123')).toBe('');
    expect(phoneMessage('12345')).not.toBe('');
  });

  it('subdomain must belong to the main domain', () => {
    const main = 'https://www.example.com';
    expect(subdomainMessage('blog.example.com', main)).toBe('');
    expect(subdomainMessage('https://shop.example.com', main)).toBe('');
    expect(subdomainMessage('blog.other.com', main)).toBe('blog.other.com does not belong to the main domain example.com.');
    expect(subdomainMessage('notexample.com', main)).toBe('notexample.com does not belong to the main domain example.com.');
    expect(subdomainMessage('www.example.com', main)).toBe('This is the main website – enter a subdomain such as blog.example.com.');
    expect(subdomainMessage('blog.example.com', main, ['blog.example.com'])).toBe('This subdomain has already been added.');
    expect(subdomainMessage('blog.example.com', 'not a url')).toBe('Enter a valid main website URL first.');
  });
});

describe('date ranges', () => {
  const now = new Date(2026, 10, 27, 15, 30);   // Nov 27, 2026
  it('presets', () => {
    expect(presetRange('today', now)).toEqual({ preset: 'today', from: '2026-11-27', to: '2026-11-27' });
    expect(presetRange('yesterday', now)).toEqual({ preset: 'yesterday', from: '2026-11-26', to: '2026-11-26' });
    expect(presetRange('7d', now).from).toBe('2026-11-21');
    expect(rangeDays(presetRange('30d', now))).toBe(30);
    expect(presetRange('last_month', now)).toEqual({ preset: 'last_month', from: '2026-10-01', to: '2026-10-31' });
    expect(presetRange('this_month', new Date(2026, 0, 3)).from).toBe('2026-01-01');
    expect(presetRange('last_month', new Date(2026, 0, 3))).toEqual({ preset: 'last_month', from: '2025-12-01', to: '2025-12-31' });
    expect(rangeParams(presetRange('all', now))).toEqual({});
  });
  it('custom range, labels and parameters', () => {
    const r = customRange('2026-11-15', '2026-11-01');   // swapped automatically
    expect(r).toEqual({ preset: 'custom', from: '2026-11-01', to: '2026-11-15' });
    expect(rangeLabel(r)).toBe('Nov 1 – 15, 2026');
    expect(rangeSpan(customRange('2025-12-30', '2026-01-02'))).toBe('Dec 30, 2025 – Jan 2, 2026');
    expect(rangeParams(r)).toEqual(expect.objectContaining({ date_from: '2026-11-01', date_to: '2026-11-15' }));
  });
});
