"""
MBTA Route Planner Agent - ENHANCED with Multiple Route Options
Keeps all existing features + adds LLM-powered multiple route generation
Version: 4.0
"""

import asyncio
import logging
import os
import sys
import json
from typing import Optional, Dict, Any, List, Tuple
from uuid import uuid4

sys.path.insert(0, '/opt/mbta-agents')

from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue import EventQueue
from a2a.types import AgentCard, AgentSkill, AgentCapabilities, Message, TextPart

from dotenv import load_dotenv
import uvicorn
from openai import OpenAI
import httpx

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# Configuration
MBTA_API_KEY = os.getenv('MBTA_API_KEY', 'c845eff5ae504179bc9cfa69914059de')
MBTA_BASE_URL = "https://api-v3.mbta.com"
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')

openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

if not MBTA_API_KEY:
    logger.warning("MBTA_API_KEY not found!")
if not OPENAI_API_KEY:
    logger.warning("OPENAI_API_KEY not found - LLM disabled!")


class PlannerExecutor(AgentExecutor):
    """Enhanced planner with ALL features + multiple route generation"""
    
    def __init__(self, openai_api_key: str, mbta_api_key: str):
        self.openai_client = OpenAI(api_key=openai_api_key) if openai_api_key else None
        self.mbta_api_key = mbta_api_key
        self.session = None
    
    def detect_multiple_routes_request(self, query: str) -> bool:
        """Detect if user wants multiple route options"""
        query_lower = query.lower()
        
        keywords = [
            "two route", "three route", "multiple route", "route option",
            "different route", "alternative", "give me options",
            "show me options", "compare routes", "ranked by",
            "several route", "provide two", "provide multiple"
        ]
        
        detected = any(kw in query_lower for kw in keywords)
        if detected:
            logger.info(f"✓ Multiple routes requested")
        return detected
    
    async def generate_multiple_routes_with_llm(
        self,
        origin: str,
        destination: str,
        num_options: int = 2
    ) -> str:
        """
        Generate multiple route options using LLM's transit knowledge.
        """
        if not self.openai_client:
            return f"LLM not available for multiple route generation."
        
        try:
            prompt = f"""You are a Boston MBTA transit expert. Generate {num_options} DIFFERENT route options from {origin} to {destination}.

MBTA System Knowledge:
- Red Line: Alewife ↔ Ashmont/Braintree (via Park Street, South Station)
- Orange Line: Oak Grove ↔ Forest Hills (via North Station, Downtown Crossing, Back Bay)
- Blue Line: Wonderland ↔ Bowdoin (via Airport, Aquarium, Government Center)
- Green Line: Multiple branches (B,C,D,E) all pass through Park Street, Kenmore

Transfer Stations:
- Park Street: Red + Green
- Downtown Crossing: Red + Orange
- Government Center: Blue + Green
- North Station: Orange + Green
- Haymarket: Orange + Green
- State: Orange + Blue

For EACH route option, provide:
- Option number
- Lines used
- Transfer stations (if any)
- Number of stops
- Estimated time
- Brief description

Make routes ACTUALLY DIFFERENT (use different transfer points or lines if possible).

Format as:

**Option 1:**
- Lines: Red Line
- Transfers: None (or "at Park Street")
- Stops: 3
- Time: ~8 minutes
- From {origin}, take Red Line towards [direction] to {destination}

**Option 2:**
- Lines: Red + Green
- Transfers: at Park Street
- Stops: 5
- Time: ~12 minutes
- From {origin}, take Red to Park Street, transfer to Green towards [direction] to {destination}

Be realistic about routes and times."""
            
            logger.info(f"🤖 Generating {num_options} route options with LLM...")
            
            response = self.openai_client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.7,
                max_tokens=600
            )
            
            routes_text = response.choices[0].message.content
            
            logger.info(f"✅ Generated {num_options} route options")
            return routes_text
            
        except Exception as e:
            logger.error(f"LLM route generation error: {e}")
            return f"Error generating multiple routes: {e}"
    
    async def extract_locations_with_llm(self, query: str) -> Tuple[Optional[str], Optional[str]]:
        """Extract origin and destination using LLM"""
        if not self.openai_client:
            logger.warning("OpenAI client not available")
            return await self.extract_locations_basic(query)
        
        prompt = f"""Extract the origin and destination locations from this transit query.

Query: "{query}"

Instructions:
- Return ONLY the two location names separated by a pipe |
- Use the exact location names mentioned
- If only destination is mentioned, use "none" for origin
- Handle variations: "harvard" could be "Harvard Square", "mit" could be "Kendall/MIT"

Format: origin|destination

Examples:
- "how do I get from park street to harvard" → park street|harvard
- "take me to harvard" → none|harvard
- "from harvard to boston university" → harvard|boston university

Response:"""

        try:
            response = self.openai_client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
                max_tokens=50
            )
            
            result = response.choices[0].message.content.strip()
            
            if "|" in result:
                parts = result.split("|")
                origin = parts[0].strip() if parts[0].strip().lower() != "none" else None
                destination = parts[1].strip() if len(parts) > 1 and parts[1].strip().lower() != "none" else None
                
                logger.info(f"✓ LLM extracted: origin='{origin}', destination='{destination}'")
                return origin, destination
            
            logger.warning(f"LLM unexpected format: {result}")
            return await self.extract_locations_basic(query)
            
        except Exception as e:
            logger.error(f"LLM extraction failed: {e}")
            return await self.extract_locations_basic(query)
    
    async def extract_locations_basic(self, query: str) -> Tuple[Optional[str], Optional[str]]:
        """Fallback: Basic parsing"""
        query_lower = query.lower()
        
        origin = None
        destination = None
        
        if " from " in query_lower and " to " in query_lower:
            parts = query_lower.split(" from ")
            if len(parts) > 1:
                from_part = parts[1]
                to_parts = from_part.split(" to ")
                if len(to_parts) >= 2:
                    origin = to_parts[0].strip()
                    destination = to_parts[1].strip()
        
        elif " to " in query_lower:
            parts = query_lower.split(" to ")
            if len(parts) >= 2:
                origin_part = parts[0].strip()
                destination = parts[1].strip()
                
                for word in ["how", "do", "i", "get", "go", "wanna", "want"]:
                    origin_part = origin_part.replace(f" {word} ", " ").strip()
                
                origin = origin_part if origin_part else None
        
        if origin:
            origin = origin.strip("?.,!").strip()
        if destination:
            destination = destination.strip("?.,!").strip()
        
        logger.info(f"✓ Basic parsing: origin='{origin}', destination='{destination}'")
        return origin, destination
    
    async def find_stop_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        """Find stop by name with fuzzy matching"""
        if not name:
            return None
        
        try:
            params = {
                "api_key": self.mbta_api_key,
                "page[limit]": 500,
                "filter[location_type]": "1"
            }
            
            logger.info(f"Searching for stop: '{name}'")
            
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{MBTA_BASE_URL}/stops",
                    params=params,
                    timeout=10
                )
                response.raise_for_status()
            
            data = response.json()
            stops = data.get("data", [])
            
            name_lower = name.lower().strip()
            matching_stops = []
            
            for stop in stops:
                stop_name = stop.get("attributes", {}).get("name", "").lower()
                if name_lower in stop_name:
                    matching_stops.append(stop)
            
            if matching_stops:
                stop = matching_stops[0]
                attributes = stop.get("attributes", {})
                
                result = {
                    "id": stop.get("id"),
                    "name": attributes.get("name"),
                    "latitude": attributes.get("latitude"),
                    "longitude": attributes.get("longitude"),
                    "address": attributes.get("address"),
                    "wheelchair_boarding": attributes.get("wheelchair_boarding")
                }
                
                logger.info(f"Found stop: {result['name']}")
                return result
            
            logger.warning(f"No stop found matching '{name}'")
            return None
        
        except Exception as e:
            logger.error(f"Error finding stop '{name}': {e}")
            return None
    
    async def get_routes_between_stops(self, origin_id: str, destination_id: str) -> List[Dict[str, Any]]:
        """Find routes serving both stops"""
        if not origin_id or not destination_id:
            return []
        
        try:
            # Get routes at origin
            params = {"api_key": self.mbta_api_key, "filter[stop]": origin_id}
            
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{MBTA_BASE_URL}/routes", params=params, timeout=10)
                response.raise_for_status()
            
            origin_routes = response.json().get("data", [])
            origin_route_ids = {r.get("id") for r in origin_routes}
            
            # Get routes at destination
            params["filter[stop]"] = destination_id
            
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{MBTA_BASE_URL}/routes", params=params, timeout=10)
                response.raise_for_status()
            
            dest_routes = response.json().get("data", [])
            dest_route_ids = {r.get("id") for r in dest_routes}
            
            # Common routes
            common_route_ids = origin_route_ids.intersection(dest_route_ids)
            
            common_routes = []
            for route in origin_routes:
                if route.get("id") in common_route_ids:
                    attributes = route.get("attributes", {})
                    common_routes.append({
                        "id": route.get("id"),
                        "short_name": attributes.get("short_name", ""),
                        "long_name": attributes.get("long_name", "Unknown"),
                        "type": attributes.get("type"),
                        "color": attributes.get("color"),
                    })
            
            logger.info(f"Found {len(common_routes)} routes between stops")
            return common_routes
        
        except Exception as e:
            logger.error(f"Error finding routes: {e}")
            return []
    
    async def get_predictions(self, stop_id: str, route_id: Optional[str] = None) -> List[Dict]:
        """Get real-time predictions"""
        if not stop_id:
            return []
        
        try:
            params = {
                "api_key": self.mbta_api_key,
                "filter[stop]": stop_id,
                "page[limit]": 5
            }
            
            if route_id:
                params["filter[route]"] = route_id
            
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{MBTA_BASE_URL}/predictions", params=params, timeout=10)
                response.raise_for_status()
            
            predictions = response.json().get("data", [])
            
            return [
                {
                    "arrival_time": p.get("attributes", {}).get("arrival_time"),
                    "departure_time": p.get("attributes", {}).get("departure_time"),
                }
                for p in predictions
            ]
        
        except Exception as e:
            logger.error(f"Error getting predictions: {e}")
            return []
    
    async def plan_route(self, origin: str, destination: str, wants_multiple: bool = False) -> Dict[str, Any]:
        """
        Plan route(s) between two locations.
        If wants_multiple=True, uses LLM to generate 2-3 options.
        """
        try:
            logger.info(f"Planning route from '{origin}' to '{destination}' (multiple: {wants_multiple})")
            
            # Find stops
            origin_stop = await self.find_stop_by_name(origin)
            if not origin_stop:
                return {
                    "ok": False,
                    "text": f"Sorry, I couldn't find a stop matching '{origin}'. Please check the name and try again."
                }
            
            dest_stop = await self.find_stop_by_name(destination)
            if not dest_stop:
                return {
                    "ok": False,
                    "text": f"Sorry, I couldn't find a stop matching '{destination}'. Please check the name and try again."
                }
            
            logger.info(f"Found stops - Origin: {origin_stop['name']}, Destination: {dest_stop['name']}")
            
            # If multiple routes requested, use LLM
            if wants_multiple:
                routes_text = await self.generate_multiple_routes_with_llm(
                    origin_stop['name'],
                    dest_stop['name'],
                    num_options=2
                )
                return {
                    "ok": True,
                    "origin": origin_stop,
                    "destination": dest_stop,
                    "text": routes_text,
                    "multiple": True
                }
            
            # Single route - check API first
            routes = await self.get_routes_between_stops(origin_stop["id"], dest_stop["id"])
            
            if not routes:
                # No direct routes - use LLM
                if self.openai_client:
                    route_desc = await self.generate_single_route_with_llm(origin_stop['name'], dest_stop['name'])
                    return {
                        "ok": True,
                        "origin": origin_stop,
                        "destination": dest_stop,
                        "text": route_desc
                    }
                else:
                    return {
                        "ok": True,
                        "text": f"No direct routes found between {origin_stop['name']} and {dest_stop['name']}. You may need to transfer."
                    }
            
            # Format single route
            route = routes[0]
            predictions = await self.get_predictions(origin_stop["id"], route.get("id"))
            
            text = f"🚇 Take the {route['long_name']} from {origin_stop['name']} to {dest_stop['name']}.\n"
            
            if predictions:
                text += f"\n⏰ Next arrivals:\n"
                for i, pred in enumerate(predictions[:3], 1):
                    arrival = pred.get("arrival_time") or pred.get("departure_time")
                    if arrival:
                        text += f"  {i}. {arrival}\n"
            
            return {
                "ok": True,
                "origin": origin_stop,
                "destination": dest_stop,
                "routes": routes,
                "predictions": predictions,
                "text": text
            }
            
        except Exception as e:
            logger.error(f"Error planning route: {e}", exc_info=True)
            return {
                "ok": False,
                "text": "Error planning route. Please try again."
            }
    
    async def generate_single_route_with_llm(self, origin: str, destination: str) -> str:
        """Generate single route description using LLM"""
        if not self.openai_client:
            return f"Route from {origin} to {destination}"
        
        try:
            prompt = f"""Provide a clear Boston MBTA route from {origin} to {destination}.

Include:
- Lines to take (Red, Orange, Blue, Green)
- Transfer stations (if needed)
- Approximate number of stops
- Estimated time

Format as one natural sentence.

Example: "From Park Street, take the Red Line towards Alewife to Harvard (3 stops, ~8 minutes)."
"""
            
            response = self.openai_client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=200
            )
            
            return response.choices[0].message.content.strip()
            
        except Exception as e:
            logger.error(f"Error: {e}")
            return f"Route from {origin} to {destination}"
    
    async def execute(self, context: RequestContext, event_queue: EventQueue):
        """Execute with multiple route support"""
        try:
            message_text = ""
            for part in context.message.parts:
                if hasattr(part, 'root') and hasattr(part.root, 'text'):
                    message_text = part.root.text
                    break
                elif hasattr(part, 'text'):
                    message_text = part.text
                    break
            
            logger.info(f"📨 Planner: '{message_text[:100]}'")
            
            # Detect if multiple routes requested
            wants_multiple = self.detect_multiple_routes_request(message_text)
            
            # Extract locations
            origin, destination = await self.extract_locations_with_llm(message_text)
            
            logger.info(f"Extracted - Origin: '{origin}', Destination: '{destination}'")
            
            # Validation
            if not destination:
                response_text = "I couldn't understand where you want to go. Please specify your destination."
                
                response_message = Message(
                    message_id=str(uuid4()),
                    parts=[TextPart(text=response_text)],
                    role="agent"
                )
                await event_queue.enqueue_event(response_message)
                return
            
            if not origin:
                response_text = f"I can help you get to {destination}! Where are you starting from? For example: 'From Park Street to {destination}'"
                
                response_message = Message(
                    message_id=str(uuid4()),
                    parts=[TextPart(text=response_text)],
                    role="agent"
                )
                await event_queue.enqueue_event(response_message)
                return
            
            # Plan route(s)
            result = await self.plan_route(origin, destination, wants_multiple)
            
            response_text = result.get("text", "Could not plan route")
            
            if result.get("ok"):
                response_text += f"\n\n✅ Route planning successful"
            
            response_message = Message(
                message_id=str(uuid4()),
                parts=[TextPart(text=response_text)],
                role="agent"
            )
            
            await event_queue.enqueue_event(response_message)
            
        except Exception as e:
            logger.error(f"Error: {e}", exc_info=True)
            error_message = Message(
                message_id=str(uuid4()),
                parts=[TextPart(text=f"Error: {str(e)}")],
                role="agent"
            )
            await event_queue.enqueue_event(error_message)
    
    async def cancel(self, context: RequestContext, event_queue: EventQueue):
        raise NotImplementedError()


def main():
    load_dotenv()
    openai_api_key = os.getenv("OPENAI_API_KEY", "")
    mbta_api_key = os.getenv("MBTA_API_KEY", "")
    
    skills = [
        AgentSkill(
            id="multiple_routes",
            name="Multiple Route Generation",
            description="Generate 2-3 different route options using LLM",
            tags=["routing", "options", "alternatives"],
            examples=["Give me two routes", "Show route options"]
        ),
        AgentSkill(
            id="route_planning",
            name="Route Planning",
            description="Plans optimal routes with real-time data",
            tags=["routing", "planning"],
            examples=["Route from X to Y"]
        ),
    ]
    
    agent_card = AgentCard(
        name="mbta-planner",
        description="MBTA route planner with multiple route options capability",
        url="http://96.126.111.107:50052/",
        version="4.0.0",
        default_input_modes=["text"],
        default_output_modes=["text"],
        skills=skills,
        capabilities=AgentCapabilities(streaming=True)
    )
    
    executor = PlannerExecutor(openai_api_key, mbta_api_key)
    handler = DefaultRequestHandler(executor, task_store=InMemoryTaskStore())
    server = A2AStarletteApplication(agent_card=agent_card, http_handler=handler)
    app = server.build()
    
    logger.info("🚀 Planner Agent v4.0 - Multiple Route Options")
    logger.info(f"✅ LLM enabled: {bool(openai_api_key)}")
    
    uvicorn.run(app, host="0.0.0.0", port=50052, log_level="info")


if __name__ == "__main__":
    main()