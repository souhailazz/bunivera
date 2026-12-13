from fastapi import APIRouter
from .files import router as files_router
from .imports import router as imports_router
from .documents import router as documents_router
from .projects import router as projects_router
from .analytics import router as analytics_router
from .devis import router as devis_router
from .fournisseurs import router as fournisseurs_router
from .search import router as search_router
from .chat import router as chat_router
from .quality import router as quality_router
from .diagrams import router as diagrams_router
from .pricing import router as pricing_router
from .customer_knowledge import router as customer_knowledge_router

api_router = APIRouter()
api_router.include_router(files_router, prefix="/files", tags=["files"])
api_router.include_router(imports_router, prefix="/imports", tags=["imports"])
api_router.include_router(documents_router, prefix="/documents", tags=["documents"])
api_router.include_router(projects_router, prefix="/projects", tags=["projects"])
api_router.include_router(analytics_router, tags=["analytics"])
api_router.include_router(devis_router, prefix="/devis", tags=["devis"])
api_router.include_router(fournisseurs_router, prefix="/fournisseurs", tags=["fournisseurs"])
api_router.include_router(search_router, prefix="/search", tags=["search"])
api_router.include_router(chat_router, prefix="/chat", tags=["chat"])
api_router.include_router(quality_router, prefix="/quality", tags=["quality"])
api_router.include_router(diagrams_router, prefix="/diagrams", tags=["diagrams"])
api_router.include_router(pricing_router, prefix="/pricing", tags=["pricing"])
api_router.include_router(customer_knowledge_router, prefix="/customer-knowledge", tags=["customer-knowledge"])
