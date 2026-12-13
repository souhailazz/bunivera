import { DossierProjectsPage } from "@/components/dossier-projects-page";
import { redirect } from "next/navigation";

export const dynamic = "force-dynamic";

export default function HomePage() {
  if (process.env.CUSTOMER_MODE?.trim().toLowerCase() === "true") {
    redirect("/workspace");
  }
  return <DossierProjectsPage />;
}
