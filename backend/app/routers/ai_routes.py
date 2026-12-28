from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import AIAssistantQuery, AIAssistantResponse
from ..auth import require_roles
from ..ai_service import ArtisanAIEngine

router = APIRouter(prefix="/ai", tags=["AI & Machine Learning Engine"])

@router.get("/demand-prediction")
def get_demand_prediction(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    ai = ArtisanAIEngine(db)
    return ai.predict_demand()

@router.get("/inventory-risk")
def get_inventory_risks(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    ai = ArtisanAIEngine(db)
    return ai.predict_inventory_risks()

@router.get("/production-plan")
def get_production_plan(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    ai = ArtisanAIEngine(db)
    return ai.generate_production_plan()

@router.post("/assistant", response_model=AIAssistantResponse)
def ask_ai_assistant(
    query_in: AIAssistantQuery,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    ai = ArtisanAIEngine(db)
    result = ai.query_assistant(query_in.question)
    return AIAssistantResponse(
        answer=result["answer"],
        context_data=result.get("context")
    )
