import { ReactNode } from 'react';

/**
 * The phone the captive portal is previewed on. It is the SAME device frame the marketing
 * site uses to show a customer buying WiFi by M-Pesa (marketing/src/components/Media.astro,
 * the `frame: 'phone'` slot): an ink bezel, rounded screen, speaker pill. An ISP sees their
 * portal exactly the way the product is explained to them.
 *
 * The screen content is laid out at a real phone width (CONTENT_W) and scaled to fit the
 * bezel as a whole, so the portal keeps its true proportions instead of re-flowing into a
 * squeezed column. `width` sizes the whole device (the marketing frame is 280px).
 */
const CONTENT_W = 300;
/** Screen height : width of a modern phone (~19.5:9). */
const SCREEN_RATIO = 2.05;
/** Bezel: 6px ink border + 6px (p-1.5) inner padding, each side. */
const BEZEL = 12;

export default function PhoneFrame({
  children,
  width = 280,
}: {
  children: ReactNode;
  width?: number;
}) {
  const screenW = width - BEZEL * 2;
  const screenH = Math.round(screenW * SCREEN_RATIO);
  const scale = screenW / CONTENT_W;
  return (
    <div className="mx-auto" style={{ width }}>
      <div className="rounded-[2.3rem] border-[6px] border-[#141414] bg-[#141414] p-1.5 shadow-[0_10px_40px_rgba(20,20,20,0.25)]">
        <div
          className="relative overflow-hidden rounded-[1.7rem] bg-black"
          style={{ width: screenW, height: screenH }}
        >
          <div className="absolute left-1/2 top-2 z-10 h-1.5 w-14 -translate-x-1/2 rounded-full bg-[#141414]/30 ring-1 ring-white/40" />
          <div
            className="overflow-y-auto"
            style={{
              width: CONTENT_W,
              height: screenH / scale,
              transform: `scale(${scale})`,
              transformOrigin: 'top left',
            }}
          >
            {children}
          </div>
        </div>
      </div>
    </div>
  );
}
