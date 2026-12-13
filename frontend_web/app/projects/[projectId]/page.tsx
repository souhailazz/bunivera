import { DossierWorkspace } from "@/components/dossier-workspace";
import { redirect } from "next/navigation";

export const dynamic = "force-dynamic";

export default function ProjectPage({
  params,
}: {
  params: {
    projectId: string;
  };
}) {
  if (process.env.CUSTOMER_MODE?.trim().toLowerCase() === "true") {
    redirect("/workspace");
  }
  return <DossierWorkspace dossierId={params.projectId} />;
}
