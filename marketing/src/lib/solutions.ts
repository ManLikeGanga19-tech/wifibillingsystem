/**
 * Solution landing pages — one per search intent a Kenyan ISP operator actually types.
 *
 * Each page answers ONE query ("hotspot billing software Kenya", "PPPoE billing
 * software", ...) in depth, rather than the homepage trying to rank for all of them at
 * once. Every claim here is something the product does today (see /features); nothing
 * aspirational, because these pages are also what the FAQ structured data is built from.
 *
 * Adding a page = adding an entry. The route (src/pages/[solution].astro), sitemap,
 * breadcrumbs, FAQPage schema and the footer's Solutions column all follow from this list.
 */

export interface SolutionSection {
  heading: string;
  intro?: string;
  points: { title: string; body: string }[];
}

export interface Solution {
  slug: string;
  /** Short label for nav/footer links. */
  label: string;
  /** <title>, <= 60 characters. */
  title: string;
  /** Meta description, 140-160 characters. */
  description: string;
  eyebrow: string;
  h1: string;
  lede: string[];
  sections: SolutionSection[];
  steps: { t: string; d: string }[];
  faqs: { q: string; a: string }[];
  related: string[];
}

export const SOLUTIONS: Solution[] = [
  {
    slug: 'hotspot-billing-software-kenya',
    label: 'Hotspot billing',
    title: 'Hotspot Billing Software Kenya — M-Pesa WiFi | WIFI.OS',
    description:
      'WiFi hotspot billing software for Kenya: customers pay by M-Pesa STK Push and are connected by your MikroTik automatically. Vouchers, data caps, SMS receipts.',
    eyebrow: 'Hotspot billing · Kenya',
    h1: 'Hotspot billing software for Kenya, paid by M-Pesa',
    lede: [
      'A customer joins your WiFi, picks a bundle on your captive portal, gets an M-Pesa prompt on their phone and enters their PIN. Seconds later your MikroTik lets them online — for exactly the time and data they paid for — and the payment is already in your ledger, attributed to that customer, that plan and that router.',
      'That is the whole of hotspot billing with WIFI.OS. No vouchers to print unless you want them, no cash to count, no staff awake at 2am to sell a bundle, and no guessing at the end of the month which router actually earned the money.',
    ],
    sections: [
      {
        heading: 'What your hotspot customers get',
        points: [
          { title: 'Pay with M-Pesa, no app', body: 'An STK Push prompt lands on the phone they are holding. No account to create, no app to install, no paybill number to type.' },
          { title: 'Online in seconds', body: 'The moment Safaricom confirms the payment, the router is told and the device is connected. Nobody at your end has to do anything.' },
          { title: 'A receipt that says when it ends', body: 'An SMS confirms the payment and the expiry time, and a reminder arrives shortly before the bundle runs out so they can top up instead of dropping offline.' },
          { title: 'Renewal, not a dead end', body: 'When time runs out they are sent straight back to your plans to buy again, with their last plan pre-selected.' },
        ],
      },
      {
        heading: 'What you get as the ISP',
        points: [
          { title: 'Plans that enforce themselves', body: 'Each plan sets its own speed and data cap on the router, per user — a 1 GB bundle really is 1 GB, and a 2 Mbps plan really is 2 Mbps.' },
          { title: 'Vouchers when you want them', body: 'Print voucher batches for resellers or cash customers. Codes avoid look-alike characters (0/O, 1/I), so they are typed right the first time.' },
          { title: 'Never a lost payment', body: 'If someone pays but does not connect — a lost callback, a router that blinked — they are reconnected automatically or with one click, with their full time intact.' },
          { title: 'Sharing, controlled', body: 'Let a bundle cover more than one device when the plan allows it, with the customer approving each extra device — so a shared password does not quietly eat your revenue.' },
        ],
      },
      {
        heading: 'Built for how Kenyan networks actually behave',
        points: [
          { title: 'Works through outages', body: 'Time and data limits live on the router itself, so a customer who paid stays online — and one who did not stays off — even when your link to our servers is down.' },
          { title: 'Your own address', body: 'Your captive portal and console live at yourname.wifios.co.ke, branded as your ISP, not ours.' },
          { title: 'Every shilling attributed', body: 'Revenue by router, by plan and by hour, so you know which site earns and when your busy hours are.' },
        ],
      },
    ],
    steps: [
      { t: 'Create your account', d: 'Five short steps; you choose yourname.wifios.co.ke.' },
      { t: 'Add your plans', d: 'Price, duration, speed and data cap for each bundle.' },
      { t: 'Enrol your MikroTik', d: 'Paste one script into RouterOS v7. The hotspot is configured for you.' },
      { t: 'Start selling', d: 'Customers pay by M-Pesa and connect on their own, day and night.' },
    ],
    faqs: [
      { q: 'Do my hotspot customers need an app or an account?', a: 'No. They connect to your WiFi, choose a plan on your captive portal and confirm an M-Pesa STK Push prompt with their PIN. Nothing to install and nothing to register.' },
      { q: 'Which routers does the hotspot billing work with?', a: 'MikroTik routers running RouterOS v7. You enrol each one by pasting a single script into its terminal, and WIFI.OS configures the hotspot and provisions every paying customer automatically.' },
      { q: 'Can I still sell vouchers for cash customers?', a: 'Yes. You can generate and print voucher batches for resellers or customers who pay cash, alongside M-Pesa payments.' },
      { q: 'What does hotspot billing cost?', a: 'KES 500 a month for the platform (free for your first month) plus 3% of hotspot sales. M-Pesa transaction charges are absorbed by WIFI.OS, not passed to you.' },
    ],
    related: ['mpesa-wifi-billing', 'mikrotik-billing-software', 'pppoe-billing-software-kenya'],
  },
  {
    slug: 'pppoe-billing-software-kenya',
    label: 'PPPoE billing',
    title: 'PPPoE Billing Software for Kenyan ISPs | WIFI.OS',
    description:
      'PPPoE billing software for Kenyan ISPs and WISPs: anniversary invoicing, paybill account numbers, automatic suspension and restoration on MikroTik, full ledger.',
    eyebrow: 'PPPoE billing · home & business clients',
    h1: 'PPPoE billing software that collects, suspends and restores on its own',
    lede: [
      'Monthly home and business clients are the steady income of a Kenyan ISP — and the biggest source of chasing. Who has paid? Who paid to the wrong account? Who is three weeks overdue and still browsing? WIFI.OS answers those questions automatically, every day, for every client.',
      'Each PPPoE client gets their own paybill account number, is invoiced on their own anniversary, is moved to a pay-to-continue page when overdue, and is restored the instant they pay. You stop being the debt collector.',
    ],
    sections: [
      {
        heading: 'Billing that runs itself',
        points: [
          { title: 'Anniversary invoicing', body: 'Every client is billed on the date they joined, not in one end-of-month rush — predictable for them and it spreads your support load across the month.' },
          { title: 'An account number per client', body: 'Each client pays to a unique paybill account number, so every payment lands against exactly the right client and the right ISP.' },
          { title: 'Mistyped payments, resolved', body: 'A customer who fat-fingers their account number lands in a review queue with a suggested match — one click reunites the money with the right client.' },
          { title: 'Record cash and bank payments too', body: 'Payments received off-system — cash, direct M-Pesa, bank transfer — are recorded against the client so the balance stays true.' },
        ],
      },
      {
        heading: 'Suspension without the midnight phone calls',
        points: [
          { title: 'Automatic suspend', body: 'Overdue clients are moved to a walled garden that shows them what they owe and how to pay, instead of a silent disconnection that becomes a support call.' },
          { title: 'Instant restore', body: 'The moment the payment confirms, the client is back online. No one at your office has to be awake for it.' },
          { title: 'The router agrees with the books', body: 'Edits to a client — plan, speed, status — are pushed to the MikroTik, so what the system says and what the network enforces never drift apart.' },
        ],
      },
      {
        heading: 'A register you can run a business on',
        intro: 'Names, plans, account numbers, balances and payment history in one place — and the network context around them.',
        points: [
          { title: 'Who is online, live', body: 'See which PPPoE clients are connected right now and diagnose a slow connection from the console.' },
          { title: 'On the map', body: 'Clients, towers, access points and fibre on one live map, so a fault shows you exactly who it affects.' },
          { title: 'Reports and exports', body: 'Revenue by period and plan, arrears, and CSV exports to reconcile against your M-Pesa statement.' },
        ],
      },
    ],
    steps: [
      { t: 'Import your clients', d: 'Add them with their plans; each gets an account number.' },
      { t: 'Connect your router', d: 'Enrol your MikroTik with one script; PPPoE secrets are managed for you.' },
      { t: 'Clients pay by paybill', d: 'Payments match by account number and post to the ledger instantly.' },
      { t: 'Arrears handle themselves', d: 'Overdue clients are suspended and restored automatically.' },
    ],
    faqs: [
      { q: 'How do PPPoE clients pay?', a: 'By M-Pesa paybill using their own unique account number, so each payment is matched to the right client automatically. Cash, direct M-Pesa and bank payments can also be recorded against a client.' },
      { q: 'What happens when a PPPoE client does not pay?', a: 'When the invoice is overdue the client is moved to a walled garden page that explains what they owe and how to pay. As soon as the payment confirms they are restored automatically.' },
      { q: 'When are PPPoE clients invoiced?', a: 'On their own anniversary — the date they joined — rather than all at once at month-end.' },
      { q: 'How much does PPPoE billing cost?', a: 'A graduated fee per active client per month: KES 40 for the first 500, KES 35 for the next 1,500 and KES 30 above 2,000, plus the KES 500 monthly platform fee. Your first month is free.' },
    ],
    related: ['mikrotik-billing-software', 'mpesa-wifi-billing', 'hotspot-billing-software-kenya'],
  },
  {
    slug: 'mikrotik-billing-software',
    label: 'MikroTik billing',
    title: 'MikroTik Billing Software (RouterOS v7) | WIFI.OS',
    description:
      'MikroTik billing software for Kenyan ISPs: enrol a RouterOS v7 router with one script, auto-provision hotspot and PPPoE users, monitor every router.',
    eyebrow: 'MikroTik · RouterOS v7',
    h1: 'MikroTik billing software: one script, and your router bills itself',
    lede: [
      'Most Kenyan ISPs already run MikroTik. WIFI.OS is built around that: you keep your routers, paste one enrolment script into the terminal, and the router appears in your console — model, version and health — ready to bill hotspot and PPPoE customers.',
      'From then on, payments drive the router. A customer pays and is provisioned; a bundle expires and the user is removed; a PPPoE client falls overdue and is suspended. You manage the business, not the router.',
    ],
    sections: [
      {
        heading: 'Router control without Winbox at midnight',
        points: [
          { title: 'One-paste enrolment', body: 'Add a RouterOS v7 router with a single script. No port-forwarding gymnastics, no manual hotspot setup.' },
          { title: 'Automatic provisioning', body: 'Hotspot users and PPPoE secrets are created, updated and removed by the system as customers pay, change plans or expire.' },
          { title: 'Limits enforced on the router', body: 'Speed and data caps are applied per user on the MikroTik itself, so they hold even if the router cannot reach us.' },
          { title: 'Many sites, one console', body: 'Every tower and site in one dashboard, with each session provisioned onto the right router automatically.' },
        ],
      },
      {
        heading: 'Know your routers are healthy',
        points: [
          { title: 'Live health', body: 'See which routers are online, their uptime and load, and get told when one goes dark.' },
          { title: 'Slow-speed diagnostics', body: 'When clients say it is slow, a built-in diagnosis checks the usual MikroTik culprits — including a missing MSS clamp, which can be restored in one click.' },
          { title: 'Load trends', body: 'Track router load and uplink oversubscription over time, before customers feel it.' },
        ],
      },
    ],
    steps: [
      { t: 'Create your account', d: 'Your console at yourname.wifios.co.ke.' },
      { t: 'Copy the enrolment script', d: 'Generated for your router from the console.' },
      { t: 'Paste it into RouterOS v7', d: 'The router phones home and appears with its health.' },
      { t: 'Bill from the console', d: 'Hotspot and PPPoE customers are provisioned automatically.' },
    ],
    faqs: [
      { q: 'Which MikroTik routers are supported?', a: 'Any MikroTik running RouterOS v7. You do not need to buy new hardware.' },
      { q: 'How do I connect my MikroTik to WIFI.OS?', a: 'Copy the enrolment script from your console and paste it into the router terminal. The router registers itself and appears in your console with its model, version and health.' },
      { q: 'What happens if the router loses internet?', a: 'Time and data limits are set on the router itself, so customers who paid stay online and those who did not stay off, even when the router cannot reach WIFI.OS.' },
    ],
    related: ['hotspot-billing-software-kenya', 'pppoe-billing-software-kenya', 'mpesa-wifi-billing'],
  },
  {
    slug: 'mpesa-wifi-billing',
    label: 'M-Pesa WiFi billing',
    title: 'M-Pesa WiFi Billing: STK Push & Paybill | WIFI.OS',
    description:
      'M-Pesa billing for Kenyan WiFi and ISPs: STK Push for hotspot bundles, paybill account numbers for PPPoE, instant provisioning and payouts on demand.',
    eyebrow: 'M-Pesa · STK Push & paybill',
    h1: 'M-Pesa WiFi billing: STK Push, paybill and a ledger you can trust',
    lede: [
      'In Kenya, internet is paid for with M-Pesa. WIFI.OS takes both ways your customers pay — STK Push prompts for hotspot bundles and paybill account numbers for monthly PPPoE clients — and turns every payment into an action on your network and a line in your ledger.',
      'No Daraja integration to build, no callback server to keep alive, no spreadsheet reconciliation at month-end. Payments are attributed the moment they land, and you withdraw your balance to your own paybill or bank whenever you choose.',
    ],
    sections: [
      {
        heading: 'Both ways Kenyans pay',
        points: [
          { title: 'STK Push for hotspot', body: 'The customer picks a bundle and confirms a prompt on their phone. Payment confirmed means device connected — automatically.' },
          { title: 'Paybill for PPPoE', body: 'Each monthly client pays to their own account number, so every payment matches the right client without anyone checking a statement.' },
          { title: 'Recovered, not lost', body: 'If a callback goes missing or a customer pays but does not connect, the payment is still matched and the customer reconnected.' },
        ],
      },
      {
        heading: 'Your money, visible and yours',
        points: [
          { title: 'A ledger, not a guess', body: 'Every shilling matched to a client, a plan and a router the instant it arrives.' },
          { title: 'Withdraw on demand', body: 'Move your balance to your paybill or bank whenever you want. Changing where you are paid needs a code sent to your email and your authenticator — the one thing an intruder would try to change.' },
          { title: 'We absorb the M-Pesa fees', body: 'Transaction charges come out of our margin, not your ledger. Our commission is shown as a visible line, never a silent deduction.' },
          { title: 'Reconcile in minutes', body: 'Exports of every payment to check against your own M-Pesa statement.' },
        ],
      },
    ],
    steps: [
      { t: 'Sign up', d: 'No Daraja keys or developer needed.' },
      { t: 'Tell us where to pay you', d: 'Your paybill or bank account for settlements.' },
      { t: 'Customers pay by M-Pesa', d: 'STK Push for hotspot, paybill for PPPoE.' },
      { t: 'Withdraw any time', d: 'Your balance, to your account, on demand.' },
    ],
    faqs: [
      { q: 'Do I need my own Daraja API integration?', a: 'No. WIFI.OS handles M-Pesa STK Push and paybill payments for you, so there is no Daraja integration or callback server for you to build or maintain.' },
      { q: 'Why do payments go to the WIFI.OS paybill first?', a: 'So every payment can be attributed the moment it arrives — to a client, a plan and a router. Your balance is yours and can be withdrawn to your own paybill or bank whenever you want.' },
      { q: 'Who pays the M-Pesa transaction charges?', a: 'WIFI.OS absorbs M-Pesa and bank transaction charges. They are not passed on to you.' },
    ],
    related: ['hotspot-billing-software-kenya', 'pppoe-billing-software-kenya', 'mikrotik-billing-software'],
  },
  {
    slug: 'fibre-isp-management-software',
    label: 'Fibre ISP software',
    title: 'Fibre ISP Management Software Kenya (FTTH) | WIFI.OS',
    description:
      'Fibre ISP software for Kenya: map OLTs, splitters, ODPs and cables, count port capacity live, see the blast radius of a fault, and bill FTTH clients by M-Pesa.',
    eyebrow: 'Fibre · FTTH outside plant',
    h1: 'Fibre ISP management software: your plant, your clients and your billing on one map',
    lede: [
      'A fibre ISP runs on knowledge that usually lives in one technician’s head or a spreadsheet nobody trusts: which splitter feeds which ODP, how many ports are left on the pole outside a new estate, and who goes offline when a cable is cut.',
      'WIFI.OS puts that outside plant on a live map next to your customers and their bills. Every client is connected to the ODP that feeds them, so capacity is counted from reality, a fault shows its blast radius in one tap, and the same client is invoiced, suspended and restored automatically through PPPoE billing.',
    ],
    sections: [
      {
        heading: 'Your outside plant, modelled properly',
        points: [
          { title: 'Plant on the map', body: 'OLTs, splitters, ODPs, poles and the cables between them, drawn on one live map, next to your radio towers if you run both.' },
          { title: 'Capacity, counted live', body: 'Every splitter and ODP shows ports used and free, counted from the clients actually connected to it, never a spreadsheet that drifts out of date.' },
          { title: 'Shortest cable route', body: 'Trace the cheapest fibre run between two points, with total metres and splice count, so you can quote a new connection quickly.' },
          { title: 'Each client on their ODP', body: 'Pick the ODP that feeds a customer when you connect them, so every port and every customer are accounted for.' },
        ],
      },
      {
        heading: 'Faults: know who is affected before they call',
        points: [
          { title: 'Blast radius in one tap', body: 'Select a point that has failed and see every customer downstream of it, instead of guessing who to call.' },
          { title: 'Send the nearest technician', body: 'Dispatch the closest technician to the fault, with the location and one-tap navigation on their phone.' },
          { title: 'Billing that agrees with the network', body: 'FTTH clients are billed like any PPPoE line: anniversary invoices, a paybill account number each, suspension when overdue and instant restore when they pay.' },
        ],
      },
    ],
    steps: [
      { t: 'Create your account', d: 'Choose yourname.wifios.co.ke.' },
      { t: 'Draw your plant', d: 'Add your OLT, splitters, ODPs and cables on the map.' },
      { t: 'Connect your clients', d: 'Import PPPoE users from your MikroTik and attach each to their ODP.' },
      { t: 'Run it from one place', d: 'Capacity, faults, technicians and billing in one console.' },
    ],
    faqs: [
      { q: 'Can I manage both fibre and wireless customers?', a: 'Yes. Fibre clients hang off ODPs and wireless clients off access points, both on the same map and billed by the same PPPoE billing engine.' },
      { q: 'How does WIFI.OS know how many ODP ports are free?', a: 'Each client is attached to the ODP that feeds them, so used and free ports are counted from the actual connections rather than typed in by hand.' },
      { q: 'What happens when a fibre cable or splitter fails?', a: 'Select the failed point on the map to see every customer downstream of it, then dispatch the nearest technician with the location on their phone.' },
    ],
    related: ['pppoe-billing-software-kenya', 'field-technician-dispatch', 'mikrotik-billing-software'],
  },
  {
    slug: 'field-technician-dispatch',
    label: 'Technician dispatch',
    title: 'Field Technician Dispatch for ISPs in Kenya | WIFI.OS',
    description:
      'Dispatch the nearest technician to an ISP fault: live technician locations, tickets with the customer and site attached, one-tap navigation and an SMS on assignment.',
    eyebrow: 'Field operations · ISPs & WISPs',
    h1: 'Field technician dispatch for ISPs: the nearest tech, the right job, on their phone',
    lede: [
      'When a customer calls to say their internet is down, most ISPs start a round of phone calls: who is nearby, who has the ladder, where exactly does this customer live? Meanwhile the customer waits, and tells their neighbours.',
      'WIFI.OS keeps your technicians, your customers and your network on the same map. A complaint becomes a ticket with the customer and the location attached, the nearest technician is suggested, and they get the job on their phone with one tap to navigate there.',
    ],
    sections: [
      {
        heading: 'From complaint to fixed',
        points: [
          { title: 'Tickets with context', body: 'Raise a complaint against a customer and the site, the location and the history come with it. Track it from open to resolved.' },
          { title: 'Nearest technician, suggested', body: 'See where your technicians are and dispatch the closest one to the fault, with no radioing around asking who is nearby.' },
          { title: 'Told by SMS', body: 'The technician gets an SMS the moment a job is assigned to them.' },
          { title: 'Navigate in one tap', body: 'The job opens straight into Google Maps or Waze on the technician’s phone, from a field app on their home screen.' },
        ],
      },
      {
        heading: 'Built for a field team, not just the office',
        points: [
          { title: 'Roles that fit', body: 'Technicians see the jobs assigned to them and the network they work on, not your revenue. Owner, Admin, Customer Care and Technician each see only what they should.' },
          { title: 'Location sharing they can see', body: 'Technicians share their location while signed in to the field app, with an always-visible indicator on their screen, so tracking is never silent.' },
          { title: 'The whole network on one map', body: 'Towers, customers, routers, fibre and leads, colour-coded by status, so a dispatcher can see the fault and the team together.' },
        ],
      },
    ],
    steps: [
      { t: 'Add your team', d: 'Invite technicians with the Technician role.' },
      { t: 'Pin your network', d: 'Place towers, routers and customers on the map.' },
      { t: 'Raise tickets', d: 'Customer care logs complaints against the customer.' },
      { t: 'Dispatch', d: 'Assign the nearest technician; they navigate there from their phone.' },
    ],
    faqs: [
      { q: 'Do technicians need a separate app?', a: 'No app store download. WIFI.OS installs as a web app on the technician’s home screen and hands navigation to Google Maps or Waze.' },
      { q: 'Can technicians see our revenue?', a: 'No. The Technician role sees assigned jobs and the network map, not payments or financial reports. The owner controls each role’s permissions.' },
      { q: 'How does WIFI.OS know which technician is nearest?', a: 'Technicians signed in to the field app share their location with the console, and the dispatcher sees the closest technician to the ticket’s location.' },
    ],
    related: ['fibre-isp-management-software', 'pppoe-billing-software-kenya', 'hotspot-billing-software-kenya'],
  },
];

export const solutionBySlug = (slug: string) => SOLUTIONS.find((s) => s.slug === slug);
