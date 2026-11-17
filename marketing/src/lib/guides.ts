/**
 * Long-form guides: the questions a Kenyan ISP operator asks BEFORE they search for software.
 * "How do I start an ISP?", "what does billing software cost?", "how do I choose one?".
 *
 * Solution pages (solutions.ts) answer "what does WIFI.OS do for X". Guides answer the wider
 * question honestly and only then show where WIFI.OS fits. Rules for every entry:
 *
 *  - No invented figures. Regulator fees change and sources disagree, so we name the licence
 *    and link the Communications Authority instead of printing a number that will go stale.
 *  - No claims about named competitors. A checklist the reader can apply to anyone is more
 *    useful than a comparison we cannot keep accurate.
 *  - WIFI.OS numbers must match /pricing exactly (seo.ts carries the same figures).
 *
 * Adding a guide = adding an entry. Route, index page, sitemap, Article + FAQPage schema and the
 * footer column all follow from this list.
 */

export type Block =
  | { p: string }
  | { h3: string }
  | { list: string[]; ordered?: boolean }
  | { note: string }
  | { table: { head: string[]; rows: string[][] } };

export interface GuideSection {
  heading: string;
  /** Anchor id for the table of contents. */
  id: string;
  blocks: Block[];
}

export interface Guide {
  slug: string;
  label: string;
  /** <title>, <= 60 characters. */
  title: string;
  /** Meta description, 140-160 characters. */
  description: string;
  eyebrow: string;
  h1: string;
  lede: string;
  /** ISO date first published / last meaningfully revised. */
  published: string;
  updated: string;
  readMinutes: number;
  sections: GuideSection[];
  faqs: { q: string; a: string }[];
  /** Solution-page slugs to point readers at. */
  related: string[];
}

const CA = 'https://www.ca.go.ke';

export const GUIDES: Guide[] = [
  // ---------------------------------------------------------------------------------------
  {
    slug: 'how-to-start-an-isp-in-kenya',
    label: 'Start an ISP in Kenya',
    title: 'How to Start an ISP in Kenya (2026 Guide) | WIFI.OS',
    description:
      'A practical guide to starting a WiFi hotspot or PPPoE internet business in Kenya: licensing, upstream bandwidth, MikroTik equipment, pricing, M-Pesa billing and growth.',
    eyebrow: 'Guide · starting out',
    h1: 'How to start an ISP in Kenya: a practical guide for 2026',
    lede:
      'Most small Kenyan ISPs start the same way: one good upstream connection, one MikroTik router, a few access points on a rooftop, and neighbours who want cheaper, faster internet. This guide walks through what it takes to turn that into a business that is licensed, profitable and does not eat your evenings: the licences, the network, the money and the customers.',
    published: '2026-11-17',
    updated: '2026-11-17',
    readMinutes: 12,
    sections: [
      {
        id: 'model',
        heading: '1. Choose your business model: hotspot, PPPoE, or both',
        blocks: [
          {
            p: 'Before buying equipment, decide how customers will pay you, because it shapes the network you build.',
          },
          { h3: 'Hotspot (pay-as-you-go WiFi)' },
          {
            p: 'Customers connect to your WiFi, see a captive portal, and buy time or data, typically from KES 10 for an hour to a few hundred shillings for a week. It suits estates, hostels, markets, matatu stages and anywhere people have smartphones but no home connection. Cash flow is daily and nobody owes you money, but income swings with the season and the payday cycle.',
          },
          { h3: 'PPPoE (monthly home and business lines)' },
          {
            p: 'Each customer gets a dedicated line, over a radio link or fibre, with a username and password on your router and a monthly bill. Revenue is predictable and customers stay for years, but you carry the work of collecting every month and cutting off those who do not pay.',
          },
          { h3: 'Both' },
          {
            p: 'Most growing Kenyan ISPs run both: a hotspot that brings in daily cash and introduces the neighbourhood to your service, and PPPoE lines that turn the best of those customers into steady monthly income. One MikroTik can serve both, on separate network segments.',
          },
        ],
      },
      {
        id: 'licensing',
        heading: '2. Get licensed by the Communications Authority of Kenya',
        blocks: [
          {
            p: 'Selling internet access in Kenya is a licensed activity, regulated by the Communications Authority of Kenya (CA). Operating without a licence risks having your equipment confiscated and your business shut down, and it locks you out of the larger customers (businesses, schools, landlords) who will ask for your licence before signing.',
          },
          {
            p: 'The licences a small ISP usually deals with are:',
          },
          {
            list: [
              'Applications Service Provider (ASP): the licence to provide internet services to the public. This is the core licence for an ISP.',
              'Network Facilities Provider (NFP): needed when you own and operate network infrastructure such as your own fibre or a wireless network. It comes in tiers by scope, and smaller regional operators fall in the lower tiers.',
              'Frequency spectrum authorisation: needed for licensed radio links. Many small WISPs use licence-exempt bands for access points, but point-to-point backhaul in licensed spectrum needs its own authorisation.',
            ],
          },
          {
            p: 'Applications typically ask for a Kenyan-registered company, a physical office, shareholder and director details, tax compliance, and (for some categories) a commitment on Kenyan shareholding. You will also need county business permits, and wayleaves wherever you run cable across property or roads.',
          },
          {
            note: `Licence fees, terms and categories are set by the CA and change from time to time. Sources we found disagree on the current figures, so we do not print them here: check the current schedule and application forms on the CA website (${CA}) before you budget.`,
          },
        ],
      },
      {
        id: 'bandwidth',
        heading: '3. Buy upstream bandwidth',
        blocks: [
          {
            p: 'Your customers share whatever internet you buy upstream. In Kenya that means a dedicated or business link from a wholesale provider or a larger ISP, delivered over fibre where you can get it, or over a radio link where you cannot.',
          },
          {
            list: [
              'Prefer a dedicated (uncontended) link for anything you resell. Shared "business" links collapse in the evening, exactly when your customers are online.',
              'Plan for oversubscription honestly. Not every customer uses their full speed at once, but if the evening peak pins your uplink at 100%, everyone feels slow. Watch your peak, not your average.',
              'Get a second, cheaper link as backup once you have paying customers. One fibre cut should not be a day without revenue.',
            ],
          },
        ],
      },
      {
        id: 'network',
        heading: '4. Build the network',
        blocks: [
          {
            p: 'A typical starter network for a Kenyan WISP looks like this:',
          },
          {
            list: [
              'A core router: a MikroTik running RouterOS v7 is the de-facto standard. It runs the hotspot, the PPPoE server, the firewall and the speed limits for every customer.',
              'Backhaul: point-to-point radios from your upstream site to your towers or rooftops.',
              'Distribution: sector antennas or access points that customers connect to, or fibre splitters (ODPs) for fibre-to-the-home.',
              'Customer equipment (CPE): an outdoor radio or ONT plus a home router for PPPoE customers. Hotspot customers just bring their phones.',
              'Power: a UPS or solar backup at every site. Outages on cheap sites are the most common reason a WISP loses customers.',
            ],
          },
          {
            p: 'Separate your hotspot and PPPoE customers onto their own network segments (VLANs) from day one, and isolate customers from each other and from your management network. It is far easier to start clean than to re-number a live network later.',
          },
        ],
      },
      {
        id: 'pricing',
        heading: '5. Price your plans',
        blocks: [
          {
            p: 'Price from your costs, then sanity-check against what neighbours already pay. Your costs per month are roughly: upstream bandwidth + site rent and power + equipment repayment + staff and transport + licence fees + software and payment charges. Divide by a realistic customer count, not the one you hope for.',
          },
          {
            list: [
              'Hotspot: a ladder of small bundles (1 hour, 1 day, 1 week) with a speed and, where you need it, a data cap. Small, frequent purchases are how hotspot customers actually buy.',
              'PPPoE: a few speed tiers, priced monthly. Keep the list short; every extra plan is another support question.',
              'Set a fair-usage policy (FUP) only if you can enforce it automatically. A promise you police by hand will be ignored.',
            ],
          },
        ],
      },
      {
        id: 'billing',
        heading: '6. Collect money without chasing it',
        blocks: [
          {
            p: 'In Kenya, your customers pay by M-Pesa. The question is whether the payment and the connection are joined up, or whether someone at your end has to read an SMS and switch a customer on by hand.',
          },
          {
            p: 'Manual collection works for twenty customers. At two hundred it is a full-time job, and it leaks: customers who say they paid, payments to the wrong account, lines that were never cut off, staff switching friends on for free. Billing software closes those gaps by connecting the payment to the router:',
          },
          {
            list: [
              'Hotspot: the customer pays by M-Pesa STK Push on the captive portal and the router lets them online automatically, for exactly the time and data they bought.',
              'PPPoE: every customer has their own paybill account number, is invoiced on schedule, is suspended to a pay page when overdue, and is restored the moment they pay.',
              'Reporting: revenue by router, plan and day, so you know which site earns and which one only costs.',
            ],
          },
          {
            p: 'This is what WIFI.OS does. See the hotspot billing and PPPoE billing pages for detail, or the cost guide below for what billing software should cost.',
          },
        ],
      },
      {
        id: 'grow',
        heading: '7. Grow carefully',
        blocks: [
          {
            list: [
              'Track churn. A customer who leaves after one month cost you an installation. Find out why before adding more.',
              'Expand where demand already is. Log every enquiry you cannot serve yet, with its location; the cluster on the map is where your next tower goes.',
              'Answer outages before customers call. Know when a router or site goes down, tell affected customers, and credit them fairly.',
              'Keep the books clean from day one. A tidy ledger is what a bank or investor asks for when you want to borrow for your next phase.',
            ],
          },
        ],
      },
    ],
    faqs: [
      {
        q: 'Do I need a licence to run a WiFi hotspot business in Kenya?',
        a: 'Yes. Providing internet access to the public is licensed by the Communications Authority of Kenya. Small ISPs typically need an Applications Service Provider licence, plus a Network Facilities Provider licence if they own network infrastructure. Check current requirements and fees on the CA website.',
      },
      {
        q: 'What equipment do I need to start a small ISP?',
        a: 'An upstream internet link, a core router (a MikroTik on RouterOS v7 is standard), backhaul radios or fibre, access points or splitters to reach customers, customer equipment for home lines, and backup power at every site.',
      },
      {
        q: 'Should I start with hotspot or PPPoE?',
        a: 'Hotspot brings daily cash with no debt collection and suits dense areas with many smartphone users. PPPoE brings predictable monthly income but needs collection and suspension. Many Kenyan ISPs start with a hotspot and add PPPoE lines for their most loyal customers.',
      },
      {
        q: 'How do Kenyan ISPs collect payments?',
        a: 'Almost entirely by M-Pesa. Hotspot customers pay by STK Push on the captive portal; PPPoE customers pay to a paybill with an account number. Billing software connects those payments to the router so customers are connected, suspended and restored automatically.',
      },
    ],
    related: ['hotspot-billing-software-kenya', 'pppoe-billing-software-kenya', 'mikrotik-billing-software'],
  },

  // ---------------------------------------------------------------------------------------
  {
    slug: 'isp-billing-software-cost-kenya',
    label: 'Billing software cost',
    title: 'ISP Billing Software Cost in Kenya (2026) | WIFI.OS',
    description:
      'What ISP billing software costs in Kenya: the pricing models, the hidden costs (M-Pesa charges, setup, per-user fees) and worked examples for hotspot and PPPoE ISPs.',
    eyebrow: 'Guide · costs',
    h1: 'What does ISP billing software cost in Kenya?',
    lede:
      'Billing software is one of the few costs that grows with your business, so the pricing model matters more than the headline number. This guide explains how billing platforms charge, the costs that do not appear on the pricing page, and what WIFI.OS costs at different sizes, with the arithmetic shown.',
    published: '2026-11-17',
    updated: '2026-11-17',
    readMinutes: 8,
    sections: [
      {
        id: 'models',
        heading: 'How billing software is priced',
        blocks: [
          {
            p: 'Most platforms for Kenyan ISPs combine some of these:',
          },
          {
            list: [
              'A flat monthly fee for the platform, whatever your size.',
              'A percentage of hotspot sales, so you pay more only when you earn more.',
              'A per-client fee for PPPoE (monthly) customers, usually per active client per month.',
              'A one-time setup or onboarding fee.',
              'Self-hosted licences: a one-off price for software you run on your own server, with hosting, backups, security and updates left to you.',
            ],
          },
          {
            p: 'None of these is wrong. What matters is that the total stays a small, predictable share of your revenue as you grow, and that you can see the total before you sign.',
          },
        ],
      },
      {
        id: 'hidden',
        heading: 'The costs that are not on the pricing page',
        blocks: [
          {
            list: [
              'M-Pesa transaction charges. Every STK Push or paybill payment carries a Safaricom charge. Ask who pays it: you, your customer, or the platform. On thousands of small hotspot payments a month it adds up quickly.',
              'Setup and migration. Importing existing PPPoE users from your router, configuring hotspots, training staff. Is it included, optional, or compulsory?',
              'SMS. Payment receipts, expiry reminders and suspension notices are sent by SMS. Check whether SMS is bundled or billed per message by your own provider.',
              'Hosting and upkeep (self-hosted only). A server, backups, security patches and someone who knows how to restore it at 2am.',
              'Revenue leakage. The most expensive "cost" is the money a weak system never collects: overdue lines that keep browsing, payments to wrong accounts that nobody matches, free sessions handed out by hand.',
            ],
          },
        ],
      },
      {
        id: 'wifios',
        heading: 'What WIFI.OS costs',
        blocks: [
          {
            table: {
              head: ['Charge', 'Price'],
              rows: [
                ['Platform', 'KES 500 per month (first month free)'],
                ['Hotspot', '3% of hotspot sales'],
                ['PPPoE, first 500 active clients', 'KES 40 per client per month'],
                ['PPPoE, next 1,500 (501-2,000)', 'KES 35 per client per month'],
                ['PPPoE, above 2,000', 'KES 30 per client per month'],
                ['Assisted setup', 'KES 10,000 one-time, optional'],
                ['M-Pesa transaction charges', 'Absorbed by WIFI.OS'],
              ],
            },
          },
          {
            p: 'PPPoE fees are charged only for active clients: a suspended customer who has not paid you costs you nothing. The tiers are marginal, like tax bands: your first 500 clients are always KES 40, the next 1,500 are KES 35, and so on.',
          },
        ],
      },
      {
        id: 'examples',
        heading: 'Worked examples',
        blocks: [
          { h3: 'A hotspot-only ISP selling KES 60,000 a month' },
          {
            p: 'KES 500 platform + 3% of 60,000 (KES 1,800) = KES 2,300 a month, about 3.8% of revenue, with M-Pesa charges already covered.',
          },
          { h3: 'A PPPoE ISP with 300 active clients' },
          {
            p: 'KES 500 platform + 300 x KES 40 (KES 12,000) = KES 12,500 a month. At an average line price of KES 2,000, that is about 2.1% of monthly revenue.',
          },
          { h3: 'A mixed ISP: 1,200 PPPoE clients and KES 150,000 of hotspot sales' },
          {
            p: 'KES 500 + 3% of 150,000 (KES 4,500) + 500 x 40 (KES 20,000) + 700 x 35 (KES 24,500) = KES 49,500 a month.',
          },
          { h3: 'At scale: 5,000 PPPoE clients' },
          {
            p: '500 x 40 + 1,500 x 35 + 3,000 x 30 = KES 162,500, a blended KES 32.50 per client, plus the KES 500 platform fee.',
          },
          {
            note: 'Try your own numbers with the calculator on the pricing page.',
          },
        ],
      },
      {
        id: 'judge',
        heading: 'How to judge any quote',
        blocks: [
          {
            list: [
              'Work out the total monthly cost at your size today and at three times your size.',
              'Ask who pays the M-Pesa charges, and get it in writing.',
              'Ask whether suspended or inactive clients are billed.',
              'Ask whether setup is optional, and what you can do yourself.',
              'Ask for a free trial on your real router with your real customers, not a demo.',
            ],
          },
        ],
      },
    ],
    faqs: [
      {
        q: 'How much does ISP billing software cost in Kenya?',
        a: 'Pricing varies by model. WIFI.OS costs KES 500 a month (first month free), plus 3% of hotspot sales and KES 40 down to KES 30 per active PPPoE client per month, with M-Pesa transaction charges absorbed.',
      },
      {
        q: 'Who pays the M-Pesa charges on hotspot payments?',
        a: 'It depends on the platform, so always ask. On WIFI.OS the M-Pesa transaction charges are absorbed by the platform, not passed to the ISP or the customer.',
      },
      {
        q: 'Am I charged for suspended PPPoE clients?',
        a: 'Not on WIFI.OS. The per-client fee applies only to active clients. A suspended customer who has not paid you costs you nothing.',
      },
      {
        q: 'Is there a setup fee?',
        a: 'Assisted setup is optional on WIFI.OS, a one-time KES 10,000 if you want help migrating clients, configuring routers and training staff. You can also set everything up yourself.',
      },
    ],
    related: ['pppoe-billing-software-kenya', 'hotspot-billing-software-kenya', 'mpesa-wifi-billing'],
  },

  // ---------------------------------------------------------------------------------------
  {
    slug: 'choosing-isp-billing-software-kenya',
    label: 'Choosing billing software',
    title: 'Choosing ISP Billing Software in Kenya: A Checklist',
    description:
      'A buyer’s checklist for ISP billing software in Kenya: M-Pesa, MikroTik automation, suspension that holds, data ownership, outages, security and support. Questions to ask any vendor.',
    eyebrow: 'Guide · buying',
    h1: 'How to choose ISP billing software in Kenya: a buyer’s checklist',
    lede:
      'Every billing platform demos well. The differences show up later: at 2am when a router reboots, at month-end when payments do not match, when a suspended customer is still streaming. This checklist is the set of questions we would ask any vendor, us included, before trusting them with a network and its money.',
    published: '2026-11-17',
    updated: '2026-11-17',
    readMinutes: 9,
    sections: [
      {
        id: 'money',
        heading: '1. Money in: M-Pesa done properly',
        blocks: [
          {
            list: [
              'Does a hotspot customer pay by STK Push on the captive portal and get connected automatically, with no SMS forwarding or manual step?',
              'Does each PPPoE customer have a unique paybill account number that routes their payment to the right account?',
              'What happens when a customer mistypes the account number? Is there a queue to match those payments, or does the money simply disappear?',
              'If Safaricom’s confirmation is delayed or lost, does the system check the payment status itself and still connect the customer?',
              'Can you record cash and bank payments against a customer so their balance stays true?',
            ],
          },
        ],
      },
      {
        id: 'enforcement',
        heading: '2. Enforcement: does unpaid really mean offline?',
        blocks: [
          {
            p: 'This is where revenue leaks, and it is the hardest thing to see in a demo. Ask to watch it happen on a real router.',
          },
          {
            list: [
              'When a PPPoE customer goes overdue, are they cut off completely, or just slowed down? A throttled line still carries WhatsApp.',
              'Is a suspended customer shown a pay page that tells them what they owe and how to pay?',
              'Are they restored automatically and immediately when they pay?',
              'If the router was unreachable at the moment of suspension or expiry, does the system retry until the router agrees, or does the customer quietly keep browsing?',
              'If an employee switches a customer on by hand, is it recorded, and with whose name?',
            ],
          },
        ],
      },
      {
        id: 'network',
        heading: '3. Network automation',
        blocks: [
          {
            list: [
              'Does it work with your routers today? For most Kenyan ISPs that means MikroTik on RouterOS v7.',
              'Can you import existing PPPoE users from the router without disrupting live sessions?',
              'When you change a customer’s plan, is the new speed pushed to the router and applied immediately?',
              'Can routers behind CGNAT (no public IP) still be managed?',
              'Will it tell you when a router or site goes offline, and which customers are affected?',
            ],
          },
        ],
      },
      {
        id: 'outages',
        heading: '4. Outages and reliability',
        blocks: [
          {
            list: [
              'If the billing platform itself is unreachable, do customers who paid stay online until their time ends?',
              'Is downtime compensated fairly and automatically, or by hand?',
              'Where is the platform hosted, how is it backed up, and how fast can it be restored?',
            ],
          },
        ],
      },
      {
        id: 'data',
        heading: '5. Your data and your customers',
        blocks: [
          {
            list: [
              'Can you export your customers, payments and invoices at any time, in a standard format?',
              'Is your data kept separate from other ISPs on the same platform, and has that been tested?',
              'Does the captive portal carry your brand and your own web address, or the vendor’s?',
              'Can staff be given only the access their role needs (owner, admin, customer care, technician)?',
              'Is two-factor authentication available for anyone who can move money?',
            ],
          },
        ],
      },
      {
        id: 'cost',
        heading: '6. Cost and terms',
        blocks: [
          {
            list: [
              'What is the total monthly cost at your size today, and at three times your size?',
              'Who pays the M-Pesa transaction charges?',
              'Are suspended or inactive customers billed?',
              'Is there a free trial on your real network, and a contract you can leave?',
            ],
          },
          {
            p: 'Our cost guide works through these numbers in detail.',
          },
        ],
      },
      {
        id: 'support',
        heading: '7. Support',
        blocks: [
          {
            list: [
              'Who answers when something breaks on a Saturday night, and how?',
              'Is there written documentation you can read without booking a call?',
              'Is the team in Kenya, and do they understand MikroTik, M-Pesa and how Kenyan customers actually pay?',
            ],
          },
        ],
      },
    ],
    faqs: [
      {
        q: 'What should ISP billing software in Kenya include?',
        a: 'At minimum: M-Pesa STK Push for hotspot customers, a unique paybill account number per PPPoE customer, automatic suspension and restoration on your MikroTik router, a queue for mistyped payments, reports by router and plan, and an export of all your data.',
      },
      {
        q: 'Why does it matter whether suspension cuts a customer off completely?',
        a: 'A line that is only slowed down still carries messaging and light browsing, so an overdue customer has little reason to pay. Effective suspension blocks everything except the pay page, and restores the line the moment payment arrives.',
      },
      {
        q: 'Can billing software manage routers without a public IP?',
        a: 'It can if the platform uses a management tunnel the router opens outwards, such as WireGuard. That is how WIFI.OS manages routers behind CGNAT.',
      },
    ],
    related: ['mikrotik-billing-software', 'pppoe-billing-software-kenya', 'hotspot-billing-software-kenya'],
  },
];

export const guideBySlug = (slug: string) => GUIDES.find((g) => g.slug === slug);
