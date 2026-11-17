import { ReactNode, useEffect, useState } from 'react';
import { BatteryFull, Signal, Wifi } from 'lucide-react';

/**
 * The phone the captive portal is previewed on: the SAME device the marketing site uses to
 * show a customer buying WiFi by M-Pesa (marketing/src/components/Media.astro, the
 * `frame: 'phone'` slot, which wraps a real Android screen recording).
 *
 * To read as that phone and not "a web page in a box", it carries what the recording shows:
 * the ink bezel and speaker pill, the real recording's 382 x 850 screen proportions, an
 * Android status bar (clock, signal, Wi-Fi, battery) and the black navigation bar (back,
 * home, recents). The portal sits between the two bars, as it does on a customer's phone.
 *
 * Content is laid out at a real phone width (CONTENT_W) and scaled as a whole, so the portal
 * keeps its true proportions. `width` sizes the whole device (the marketing frame is 280px).
 */
const CONTENT_W = 300;
/** Screen height : width of the marketing recording (850 / 382). */
const SCREEN_RATIO = 850 / 382;
/** Bezel: 6px ink border + 6px (p-1.5) inner padding, each side. */
const BEZEL = 12;
/** System bars, in content (unscaled) pixels. */
const STATUS_H = 26;
const NAV_H = 34;

function useClock() {
  const fmt = () => {
    const d = new Date();
    return `${d.getHours()}:${String(d.getMinutes()).padStart(2, '0')}`;
  };
  const [now, setNow] = useState(fmt);
  useEffect(() => {
    const id = window.setInterval(() => setNow(fmt()), 30_000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

export default function PhoneFrame({
  children,
  width = 280,
}: {
  children: ReactNode;
  width?: number;
}) {
  const clock = useClock();
  const screenW = width - BEZEL * 2;
  const screenH = Math.round(screenW * SCREEN_RATIO);
  const scale = screenW / CONTENT_W;
  const contentH = screenH / scale;
  return (
    <div className="mx-auto" style={{ width }}>
      <div className="rounded-[2.3rem] border-[6px] border-[#141414] bg-[#141414] p-1.5 shadow-[0_10px_40px_rgba(20,20,20,0.25)]">
        <div
          className="relative overflow-hidden rounded-[1.7rem] bg-black"
          style={{ width: screenW, height: screenH }}
        >
          <div
            className="flex flex-col"
            style={{
              width: CONTENT_W,
              height: contentH,
              transform: `scale(${scale})`,
              transformOrigin: 'top left',
            }}
          >
            {/* Android status bar, with the speaker pill over it as on the marketing phone */}
            <div
              className="relative flex shrink-0 items-center justify-between bg-black px-5 text-white"
              style={{ height: STATUS_H }}
              aria-hidden="true"
            >
              <span className="text-[11px] font-medium tabular-nums">{clock}</span>
              <span className="absolute left-1/2 top-2 h-1.5 w-14 -translate-x-1/2 rounded-full bg-white/25" />
              <span className="flex items-center gap-1">
                <Signal className="h-3 w-3" />
                <Wifi className="h-3 w-3" />
                <BatteryFull className="h-3.5 w-3.5" />
              </span>
            </div>

            {/* the portal */}
            <div className="min-h-0 flex-1 overflow-y-auto bg-white">{children}</div>

            {/* Android navigation bar: recents, home, back */}
            <div
              className="flex shrink-0 items-center justify-around bg-black px-12"
              style={{ height: NAV_H }}
              aria-hidden="true"
            >
              <span className="h-2.5 w-2.5 rounded-[2px] bg-white/70" />
              <span className="h-3.5 w-3.5 rounded-full border-2 border-white/70" />
              <span
                className="h-0 w-0 border-y-[6px] border-r-[9px] border-y-transparent border-r-white/70"
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
