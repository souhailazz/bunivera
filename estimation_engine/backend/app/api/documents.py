
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from .. import repo_unified

router = APIRouter()

@router.get("/")
async def list_documents(q: str = None, document_type: str = None, limit: int = 50, offset: int = 0):
	"""
	List documents with optional filters.
	"""
	return JSONResponse({"items": repo_unified.list_documents(q=q, document_type=document_type, limit=limit, offset=offset)})

@router.get("/{document_id}/line-items")
async def list_document_line_items(document_id: int, limit: int = 500):
	"""
	List line items for a specific document.
	"""
	return JSONResponse({"items": repo_unified.list_line_items(document_id=document_id, limit=limit)})


@router.get("/{document_id}/source")
async def get_document_source(document_id: int):
    """Serve only the hash-verified source file attached to this document."""
    source = repo_unified.get_document_source_file(document_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source du document introuvable ou non vérifiée.")
    return FileResponse(
        source["path"],
        media_type=source["media_type"],
        filename=source["filename"],
        headers={"X-Bunivera-Source-SHA256": source["file_hash"]},
    )

@router.get("/{entity_type}/{entity_id}/attributes")
async def list_entity_attributes(entity_type: str, entity_id: int):
	"""
	List attributes for a given entity type and ID.
	"""
	return JSONResponse({"items": repo_unified.list_attributes(entity_type=entity_type, entity_id=entity_id)})
