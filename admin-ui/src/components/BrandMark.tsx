/** The WIFI.OS mark (canonical source: /brand/wifios-mark.svg). Drawn in currentColor. */
export default function BrandMark({ size = 18, className = '' }: { size?: number; className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 7 7"
      width={size}
      height={size}
      fill="currentColor"
      aria-hidden="true"
      className={className}
    >
      <path d="M0 4A3 3 0 0 1 3 7H2A2 2 0 0 0 0 5ZM0 2A5 5 0 0 1 5 7H4A4 4 0 0 0 0 3ZM0 0A7 7 0 0 1 7 7H6A6 6 0 0 0 0 1ZM0 5.7h1.3V7H0Z" />
    </svg>
  );
}
