import { Component, ElementRef, computed, input, model, signal, viewChild } from '@angular/core';
import {
  DateRange, LIST_PRESETS, PRESET_LABEL, RangePreset, customRange, isoDay, presetRange, rangeLabel, rangeSpan,
} from '../../core/date-range';

/** Date range picker: a button showing the chosen range ("Last 30 days · Oct 29 – Nov 27, 2026") that opens a
 *  panel with quick ranges (Today, Yesterday, Last 7 days, …) and a custom From / To range.
 *  Disclosure pattern: closes on a choice, an outside click or Escape (focus returns to the button). */
@Component({
  selector: 'app-date-range-filter',
  host: {
    class: 'drf-host',
    '(document:click)': 'onDocumentClick($event)',
    '(document:keydown.escape)': 'close(true)',
  },
  styleUrl: './date-range-filter.css',
  template: `
    <div class="drf" #root [class.drf-compact]="compact()">
      @if (!compact()) { <span class="drf-label" [id]="uid + '-label'">{{ label() }}</span> }
      <button type="button" class="drf-btn" #trigger [class.is-open]="open()" [class.is-set]="value().preset !== 'all'"
              [attr.aria-expanded]="open()" [attr.aria-controls]="uid + '-panel'"
              [attr.aria-label]="label() + ': ' + current() + (value().from ? ', ' + span() : '')"
              (click)="toggle()">
        <svg class="drf-ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2.5"/><path d="M3 10h18M8 3v4M16 3v4"/></svg>
        <span class="drf-text">
          <span class="drf-current">{{ current() }}</span>
          @if (value().from && value().preset !== 'custom') { <span class="drf-span">{{ span() }}</span> }
        </span>
        <svg class="drf-caret" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </button>

      <div class="drf-panel" [id]="uid + '-panel'" role="group" [attr.aria-label]="'Choose ' + label().toLowerCase()" [hidden]="!open()">
        <div class="drf-presets">
          <p class="drf-title">Quick ranges</p>
          <ul>
            @for (p of presets(); track p) {
              <li>
                <button type="button" class="drf-preset" [attr.aria-pressed]="value().preset === p" (click)="choose(p)">
                  <span>{{ presetLabel[p] }}</span>
                  @if (p !== 'all') { <span class="drf-hint">{{ spanOf(p) }}</span> }
                </button>
              </li>
            }
          </ul>
        </div>
        <form class="drf-custom" novalidate (submit)="applyCustom($event)">
          <p class="drf-title">Custom range</p>
          <div class="drf-dates">
            <div>
              <label [for]="uid + '-from'">From</label>
              <input [id]="uid + '-from'" type="date" [max]="to() || today" [value]="from()" (input)="from.set($any($event.target).value)" (blur)="fixDate('from', $event)"
                     [attr.aria-describedby]="customError() ? uid + '-err' : null">
            </div>
            <div>
              <label [for]="uid + '-to'">To</label>
              <input [id]="uid + '-to'" type="date" [attr.min]="from() || null" [max]="today" [value]="to()" (input)="to.set($any($event.target).value)" (blur)="fixDate('to', $event)"
                     [attr.aria-describedby]="customError() ? uid + '-err' : null">
            </div>
          </div>
          <p class="drf-error" [id]="uid + '-err'" role="alert">{{ customError() }}</p>
          <div class="drf-actions">
            <button type="button" class="btn btn-secondary btn-small" (click)="close(true)">Cancel</button>
            <button type="submit" class="btn btn-primary btn-small">Apply</button>
          </div>
        </form>
      </div>
    </div>
  `,
})
export class DateRangeFilter {
  private static seq = 0;
  readonly uid = 'drf-' + ++DateRangeFilter.seq;
  private readonly root = viewChild<ElementRef<HTMLElement>>('root');
  private readonly trigger = viewChild<ElementRef<HTMLButtonElement>>('trigger');

  /** Two-way bound range: [(value)]="range" */
  readonly value = model<DateRange>(presetRange('all'));
  readonly presets = input<RangePreset[]>(LIST_PRESETS);
  readonly label = input('Date');
  /** true: no visible label (e.g. in a page header) */
  readonly compact = input(false);

  readonly presetLabel = PRESET_LABEL;
  readonly today = isoDay(new Date());
  readonly open = signal(false);
  readonly from = signal('');
  readonly to = signal('');
  readonly customError = signal('');
  readonly current = computed(() => rangeLabel(this.value()));
  readonly span = computed(() => rangeSpan(this.value()));

  spanOf(p: RangePreset): string { return rangeSpan(presetRange(p)); }

  toggle(): void {
    if (this.open()) { this.close(false); return; }
    const v = this.value();
    this.from.set(v.from ?? '');
    this.to.set(v.to ?? '');
    this.customError.set('');
    this.open.set(true);
  }

  choose(p: RangePreset): void {
    this.value.set(presetRange(p));
    this.close(true);
  }

  /** When a date field is left: no day after today, and To not before From. (Not while typing – the year is
   *  typed digit by digit and would be "corrected" half-way.) The picker itself already blocks these days. */
  fixDate(which: 'from' | 'to', event: Event): void {
    const input = event.target as HTMLInputElement;
    let v = input.value;
    if (!v) return;
    this.customError.set('');
    if (v > this.today) {
      v = this.today;
      this.customError.set('Future dates are not allowed – changed to today.');
    }
    if (which === 'to' && this.from() && v < this.from()) {
      v = this.from();
      this.customError.set('The end date cannot be before the start date – changed to the start date.');
    }
    if (which === 'from' && this.to() && v > this.to()) this.to.set(v);
    input.value = v;
    (which === 'from' ? this.from : this.to).set(v);
  }

  applyCustom(event: Event): void {
    event.preventDefault();
    const from = this.from(), to = this.to();
    if (!from || !to) { this.customError.set('Choose both a start and an end date.'); return; }
    if (from > this.today || to > this.today) { this.customError.set('Future dates are not allowed.'); return; }
    if (from < '2000-01-01') { this.customError.set('Enter a valid start date.'); return; }
    this.value.set(customRange(from, to));
    this.close(true);
  }

  close(returnFocus: boolean): void {
    if (!this.open()) return;
    this.open.set(false);
    if (returnFocus) this.trigger()?.nativeElement.focus();
  }

  onDocumentClick(event: MouseEvent): void {
    if (this.open() && !this.root()?.nativeElement.contains(event.target as Node)) this.close(false);
  }
}
