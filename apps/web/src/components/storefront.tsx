"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import Icon from "./icon";

export type StorePreview = {
  launch_plan_id: string; name: string; currency: string; margin_floor_pct: string; note: string;
  estimated_costs: { shirt: string; shipping: string };
  products: { id: string; name: string; colour: string; price: string; margin_pct: string; price_source: string }[];
};

// Only pictures shipped with the app are ever shown, whatever an update names.
const PICTURES = new Set(["night_owl", "slow_tide", "day_one"]);

export function money(amount: string | number, currency = "USD") {
  const value = Number(amount);
  return new Intl.NumberFormat(undefined, { style: "currency", currency, currencyDisplay: "narrowSymbol", minimumFractionDigits: Number.isInteger(value) ? 0 : 2 }).format(value);
}

export function Shirts({ designs, size = "m" }: { designs: string[]; size?: "s" | "m" }) {
  const known = designs.filter(id => PICTURES.has(id));
  if (!known.length) return null;
  return <div className={`s-shots s-shots--${size}`} data-count={known.length}>{known.map(id =>
    // eslint-disable-next-line @next/next/no-img-element -- small local vectors gain nothing from the image service
    <span key={id} className={`s-shot s-shot--${id}`}><img src={`/store/${id}.svg`} alt="" width={240} height={256} /></span>)}</div>;
}

/** The shop as a small card, for the chat and for Live. */
export function StoreCard({ shop }: { shop: StorePreview }) {
  return <Link href={`/store/${shop.launch_plan_id}`} className="s-card" aria-label={`See the ${shop.name} store preview`}>
    <Shirts designs={shop.products.map(item => item.id)} size="s" />
    <span className="s-card-foot"><span><strong>{shop.name}</strong><span>Store preview, not published</span></span><Icon name="chevron" size={16} /></span>
  </Link>;
}

export function useStorePreview(planId: string | null, organizationId: string) {
  const [shop, setShop] = useState<StorePreview | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!planId) return;
    let current = true;
    api<StorePreview>(`/v1/business-launch/plans/${encodeURIComponent(planId)}/storefront`, { expectedOrganization: organizationId })
      .then(value => { if (current) { setShop(value); setError(""); } })
      .catch(err => { if (current) setError((err as Error).message); });
    return () => { current = false; };
  }, [planId, organizationId]);
  return { shop, error };
}

/** What a shopper would see, with a note to the owner about where each price came from. */
export function StorePage({ planId, organizationId }: { planId: string; organizationId: string }) {
  const { shop, error } = useStorePreview(planId, organizationId);
  const [lead, ...rest] = shop?.products || [];
  return <main id="main-content" className="s-page">
    <div className="s-bar"><Link href="/live" aria-label="Back to Live"><Icon name="back" size={20} /></Link><span>Preview. Nothing is published.</span></div>
    {error && <div className="s-missing" role="alert"><h1>There’s no store to show</h1><p>{error}</p><Link className="c-secondary" href="/live">Back to Live</Link></div>}
    {!shop && !error && <p className="stream-status" role="status">Opening your store…</p>}
    {shop && lead && <>
      <header className="s-brand"><h1>{shop.name}</h1></header>
      <section className={`s-hero s-shot--${lead.id}`}>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={`/store/${lead.id}.svg`} alt={`${lead.colour} ${lead.name}`} width={240} height={256} />
        <div><h2>{lead.name}</h2><p>{lead.colour}</p><strong>{money(lead.price, shop.currency)}</strong></div>
      </section>
      <ul className="s-grid">{rest.map(item => <li key={item.id}>
        <span className={`s-shot s-shot--${item.id}`}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={`/store/${item.id}.svg`} alt={`${item.colour} ${item.name}`} width={240} height={256} /></span>
        <strong>{item.name}</strong><span>{item.colour}</span><b>{money(item.price, shop.currency)}</b></li>)}</ul>
      <section className="s-owner" aria-label="Behind the prices"><h2>Behind the prices</h2>
        <p>Each shirt costs about {money(shop.estimated_costs.shirt)} to print and {money(shop.estimated_costs.shipping)} to ship. Gluons priced them to keep at least {Number(shop.margin_floor_pct)}% of every sale.</p>
        <ul>{shop.products.map(item => <li key={item.id}><span>{item.name}{item.price_source === "owner" && <em>Your price</em>}</span><b>You keep {Math.round(Number(item.margin_pct))}%</b></li>)}</ul>
        <p className="s-fine">{shop.note}</p>
        <Link className="c-primary" href="/providers">Connect a real store</Link>
      </section>
    </>}
  </main>;
}
