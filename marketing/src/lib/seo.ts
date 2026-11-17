/**
 * Structured data (schema.org JSON-LD) for the marketing site — one source of truth.
 *
 * Rules this file keeps, because search engines penalise the alternative:
 *   - Every fact here is TRUE and VISIBLE on the site (pricing, FAQ answers, address).
 *     Markup that disagrees with the page is a manual-action risk, not a ranking boost.
 *   - No invented ratings, reviews or social profiles. Add aggregateRating only when there
 *     are real, on-page reviews to back it.
 *   - Entities are linked by @id, so Google sees ONE organisation publishing ONE product
 *     across every page, instead of a dozen disconnected fragments.
 */

export const SITE = 'https://wifios.co.ke';
export const BRAND = 'WIFI.OS';

const ORG_ID = `${SITE}/#organization`;
const WEBSITE_ID = `${SITE}/#website`;
const APP_ID = `${SITE}/#software`;

type Json = Record<string, unknown>;

export function organization(): Json {
  return {
    '@type': 'Organization',
    '@id': ORG_ID,
    name: 'Danamo Tech Ltd',
    alternateName: 'Danamo Tech',
    url: 'https://danamotech.co.ke',
    logo: { '@type': 'ImageObject', url: `${SITE}/logo.png`, width: 512, height: 512 },
    email: 'hello@wifios.co.ke',
    address: {
      '@type': 'PostalAddress',
      addressLocality: 'Mombasa',
      addressRegion: 'Mombasa County',
      addressCountry: 'KE',
    },
    areaServed: { '@type': 'Country', name: 'Kenya' },
    contactPoint: [
      {
        '@type': 'ContactPoint',
        contactType: 'customer support',
        email: 'support@wifios.co.ke',
        areaServed: 'KE',
        availableLanguage: ['en', 'sw'],
      },
      {
        '@type': 'ContactPoint',
        contactType: 'sales',
        email: 'hello@wifios.co.ke',
        areaServed: 'KE',
        availableLanguage: ['en', 'sw'],
      },
    ],
    brand: { '@id': APP_ID },
  };
}

export function website(): Json {
  return {
    '@type': 'WebSite',
    '@id': WEBSITE_ID,
    url: `${SITE}/`,
    name: BRAND,
    description: 'Hotspot and PPPoE billing software for Kenyan ISPs, paid by M-Pesa.',
    inLanguage: 'en-KE',
    publisher: { '@id': ORG_ID },
  };
}

/** The product. Pricing mirrors /pricing exactly — change both together. */
export function softwareApplication(): Json {
  return {
    '@type': 'SoftwareApplication',
    '@id': APP_ID,
    name: BRAND,
    url: `${SITE}/`,
    applicationCategory: 'BusinessApplication',
    applicationSubCategory: 'ISP billing software',
    operatingSystem: 'Web',
    description:
      'ISP billing software for Kenya: hotspot and PPPoE billing paid by M-Pesa STK Push and ' +
      'paybill, automatic MikroTik provisioning, suspension and restoration, and a full payment ledger.',
    image: `${SITE}/og.png`,
    publisher: { '@id': ORG_ID },
    areaServed: { '@type': 'Country', name: 'Kenya' },
    inLanguage: 'en-KE',
    featureList: [
      'M-Pesa STK Push and paybill (C2B) payments',
      'Hotspot billing with captive portal and vouchers',
      'PPPoE billing with anniversary invoicing and account numbers',
      'Automatic suspension and restoration',
      'MikroTik RouterOS v7 provisioning and monitoring',
      'Payment ledger, reports and payouts to paybill or bank',
      'SMS receipts and renewal reminders',
      'Network map, fibre plant and technician dispatch',
    ],
    offers: {
      '@type': 'Offer',
      url: `${SITE}/pricing/`,
      price: '500',
      priceCurrency: 'KES',
      availability: 'https://schema.org/InStock',
      description:
        'KES 500 per month platform fee (first month free), plus 3% of hotspot sales and a ' +
        'graduated PPPoE fee of KES 40 to KES 30 per active client per month.',
      priceSpecification: {
        '@type': 'UnitPriceSpecification',
        price: '500',
        priceCurrency: 'KES',
        unitCode: 'MON',
        referenceQuantity: { '@type': 'QuantitativeValue', value: 1, unitCode: 'MON' },
      },
      seller: { '@id': ORG_ID },
    },
  };
}

export function faqPage(faqs: { q: string; a: string }[]): Json {
  return {
    '@type': 'FAQPage',
    mainEntity: faqs.map((f) => ({
      '@type': 'Question',
      name: f.q,
      acceptedAnswer: { '@type': 'Answer', text: f.a },
    })),
  };
}

export interface Crumb {
  name: string;
  path: string;
}

export function breadcrumbs(items: Crumb[]): Json {
  const all = [{ name: 'Home', path: '/' }, ...items];
  return {
    '@type': 'BreadcrumbList',
    itemListElement: all.map((c, i) => ({
      '@type': 'ListItem',
      position: i + 1,
      name: c.name,
      item: `${SITE}${c.path}`,
    })),
  };
}

export function webPage(opts: { path: string; title: string; description: string }): Json {
  return {
    '@type': 'WebPage',
    '@id': `${SITE}${opts.path}#webpage`,
    url: `${SITE}${opts.path}`,
    name: opts.title,
    description: opts.description,
    isPartOf: { '@id': WEBSITE_ID },
    about: { '@id': APP_ID },
    inLanguage: 'en-KE',
  };
}

/** A guide (src/lib/guides.ts). Authored and published by the organization; no invented
 *  ratings or authors. */
export function article(opts: {
  path: string;
  headline: string;
  description: string;
  published: string;
  updated: string;
}): Json {
  return {
    '@type': 'Article',
    '@id': `${SITE}${opts.path}#article`,
    headline: opts.headline,
    description: opts.description,
    datePublished: opts.published,
    dateModified: opts.updated,
    author: { '@id': ORG_ID },
    publisher: { '@id': ORG_ID },
    mainEntityOfPage: { '@id': `${SITE}${opts.path}#webpage` },
    image: `${SITE}/og.png`,
    inLanguage: 'en-KE',
  };
}

/** One @graph per page: the site-wide entities plus whatever the page adds. */
export function graph(...nodes: Json[]): string {
  return JSON.stringify({
    '@context': 'https://schema.org',
    '@graph': [organization(), website(), ...nodes],
  }).replace(/</g, '\\u003c'); // never let content close the <script> tag
}
