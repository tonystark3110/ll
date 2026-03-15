"""
MBTA Stop Finder Agent - SLIM Wrapper with Full Logic
Comprehensive stop/station searching with route detection and accessibility info
Incorporates all logic from main.py into SLIM transport
"""

import asyncio
import logging
import os
import sys
import string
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
import httpx

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# Configuration
MBTA_API_KEY = os.getenv('MBTA_API_KEY', 'c845eff5ae504179bc9cfa69914059de')
MBTA_BASE_URL = "https://api-v3.mbta.com"

if not MBTA_API_KEY:
    logger.warning("MBTA_API_KEY not found in environment variables!")


class StopFinderExecutor(AgentExecutor):
    """
    Full-featured SLIM stop finder with all logic from main.py
    """
    
    def __init__(self, mbta_api_key: str):
        self.mbta_api_key = mbta_api_key
    
    def extract_route_from_query(self, query: str) -> Optional[str]:
        """
        Extract route/line name from user query.
        
        Examples:
            "stops on red line" → "Red"
            "green line stations" → "Green-B"
            "how many stops on orange line" → "Orange"
            "list blue line stops" → "Blue"
        """
        query_lower = query.lower()
        
        # Map of keywords to MBTA route IDs
        route_mapping = {
            "red line": "Red",
            "red": "Red",
            "orange line": "Orange",
            "orange": "Orange",
            "blue line": "Blue",
            "blue": "Blue",
            "green line": "Green-B",  # Default to B branch
            "green": "Green-B",
            "green-b": "Green-B",
            "green b": "Green-B",
            "green-c": "Green-C",
            "green c": "Green-C",
            "green-d": "Green-D",
            "green d": "Green-D",
            "green-e": "Green-E",
            "green e": "Green-E",
            "mattapan": "Mattapan",
            "mattapan line": "Mattapan",
            "silver line": "741",
            "silver": "741",
            "commuter rail": "Commuter",
        }
        
        for keyword, route_id in route_mapping.items():
            if keyword in query_lower:
                logger.info(f"Detected route: {route_id} from keyword '{keyword}'")
                return route_id
        
        return None
    
    def extract_search_terms(self, query: str) -> set:
        """
        Extract meaningful search terms from query.
        Removes common words and punctuation.
        """
        # Remove punctuation
        query_clean = query.translate(str.maketrans('', '', string.punctuation))
        
        # Words to exclude
        common_words = {
            'find', 'the', 'nearest', 'station', 'to', 'near', 'search', 'for',
            'show', 'me', 'where', 'is', 'stops', 'on', 'in', 'at', 'list',
            'how', 'many', 'are', 'there', 'what', 'can', 'get', 'have',
            'been', 'been', 'have', 'has', 'do', 'does', 'by', 'from',
            'all', 'line', 'lines', 'station', 'stations', 'stop'
        }
        
        # Extract words
        query_words = set(query_clean.lower().split()) - common_words
        
        # Filter out very short words
        query_words = {w for w in query_words if len(w) >= 3}
        
        logger.info(f"Extracted search terms: {query_words}")
        return query_words
    
    async def find_stops(
        self,
        query: Optional[str] = None,
        route: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Find MBTA stops using the real API.
        Handles filtering by name and/or route.
        """
        try:
            logger.info(f"Finding stops - query: '{query}', route: '{route}'")
            
            # Build API request
            params = {
                "api_key": self.mbta_api_key,
                "page[limit]": 500
            }
            
            # Filter by route if specified
            if route:
                params["filter[route]"] = route
                logger.info(f"Filtering stops by route: {route}")
            else:
                # Only filter by location_type if not filtering by route
                params["filter[location_type]"] = "1"  # Only stations
            
            # Make API request
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{MBTA_BASE_URL}/stops",
                    params=params,
                    timeout=10
                )
                response.raise_for_status()
            
            data = response.json()
            all_stops = data.get("data", [])
            
            logger.info(f"Fetched {len(all_stops)} stops from MBTA API")
            
            # Filter by name if query specified
            if query:
                query_lower = query.lower().strip()
                logger.info(f"Filtering by name: '{query}'")
                
                filtered_stops = []
                for stop in all_stops:
                    stop_name = stop.get("attributes", {}).get("name", "").lower()
                    # Check if query is in the stop name
                    if query_lower in stop_name:
                        filtered_stops.append(stop)
                
                stops = filtered_stops
                logger.info(f"Found {len(stops)} stops matching '{query}'")
            else:
                stops = all_stops
            
            # Handle empty results
            if len(stops) == 0:
                if route:
                    search_text = f"on the {route} Line"
                elif query:
                    search_text = f"matching '{query}'"
                else:
                    search_text = "in that area"
                
                return {
                    "ok": True,
                    "count": 0,
                    "stops": [],
                    "text": f"Sorry, I couldn't find any stops {search_text}. Please check and try again.",
                    "query": query,
                    "route": route
                }
            
            # Process stops - extract full details
            processed_stops = []
            
            for stop in stops[:50]:  # Limit to 50 results
                attributes = stop.get("attributes", {})
                
                stop_info = {
                    "id": stop.get("id"),
                    "name": attributes.get("name", "Unknown"),
                    "description": attributes.get("description"),
                    "latitude": attributes.get("latitude"),
                    "longitude": attributes.get("longitude"),
                    "wheelchair_accessible": attributes.get("wheelchair_boarding") == 1,
                    "location_type": attributes.get("location_type"),
                    "municipality": attributes.get("municipality"),
                    "address": attributes.get("address"),
                    "platform_code": attributes.get("platform_code"),
                    "platform_name": attributes.get("platform_name")
                }
                
                processed_stops.append(stop_info)
            
            # Create response text
            if route:
                # Route-specific response
                text = f"🚇 The {route} Line has {len(stops)} stop(s):\n\n"
                for i, stop in enumerate(processed_stops[:20]):
                    name = stop["name"]
                    wheelchair = " ♿" if stop.get("wheelchair_accessible") else ""
                    text += f"{i+1}. {name}{wheelchair}\n"
                
                if len(stops) > 20:
                    text += f"\n... and {len(stops) - 20} more stops"
            
            elif query:
                if len(stops) == 1:
                    # Single result - provide detailed info
                    stop = processed_stops[0]
                    text = f"🚉 Found: {stop['name']}"
                    if stop.get('municipality'):
                        text += f" in {stop['municipality']}"
                    if stop.get('address'):
                        text += f"\n📍 {stop['address']}"
                    if stop.get('wheelchair_accessible'):
                        text += "\n♿ Wheelchair accessible"
                else:
                    # Multiple results - list them
                    text = f"🚉 Found {len(stops)} stop(s) matching '{query}':\n\n"
                    for i, stop in enumerate(processed_stops[:15]):
                        name = stop["name"]
                        municipality = stop.get("municipality", "")
                        wheelchair = " ♿" if stop.get("wheelchair_accessible") else ""
                        
                        stop_line = f"{i+1}. {name}"
                        if municipality:
                            stop_line += f" ({municipality})"
                        stop_line += wheelchair
                        
                        text += stop_line + "\n"
                    
                    if len(stops) > 15:
                        text += f"\n... and {len(stops) - 15} more stops"
            else:
                # General listing
                text = f"📍 The MBTA system has {len(stops)} stops across all lines. "
                text += "What specific stop or line are you looking for?"
            
            return {
                "ok": True,
                "count": len(stops),
                "stops": processed_stops,
                "text": text,
                "query": query,
                "route": route,
                "summary": f"{len(stops)} stop(s) found"
            }
        
        except Exception as e:
            logger.error(f"Error finding stops: {e}", exc_info=True)
            return {
                "ok": False,
                "error": str(e),
                "text": "An error occurred while searching for stops. Please try again later."
            }
    
    async def get_stop_details(self, stop_id: str) -> Dict[str, Any]:
        """
        Get detailed information about a specific stop.
        """
        try:
            logger.info(f"Fetching stop details for ID: {stop_id}")
            
            params = {
                "api_key": self.mbta_api_key,
                "include": "parent_station,facilities"
            }
            
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{MBTA_BASE_URL}/stops/{stop_id}",
                    params=params,
                    timeout=10
                )
                response.raise_for_status()
            
            data = response.json()
            stop = data.get("data", {})
            
            if not stop:
                return {
                    "ok": False,
                    "error": f"Stop not found: {stop_id}",
                    "text": f"Could not find stop with ID {stop_id}"
                }
            
            attributes = stop.get("attributes", {})
            
            stop_info = {
                "id": stop.get("id"),
                "name": attributes.get("name", "Unknown"),
                "description": attributes.get("description"),
                "latitude": attributes.get("latitude"),
                "longitude": attributes.get("longitude"),
                "wheelchair_accessible": attributes.get("wheelchair_boarding") == 1,
                "platform_code": attributes.get("platform_code"),
                "platform_name": attributes.get("platform_name"),
                "municipality": attributes.get("municipality"),
                "address": attributes.get("address")
            }
            
            text = f"🚉 {stop_info['name']}"
            if stop_info.get('address'):
                text += f"\n📍 {stop_info['address']}"
            if stop_info.get('wheelchair_accessible'):
                text += "\n♿ Wheelchair accessible"
            if stop_info.get('description'):
                text += f"\n{stop_info['description']}"
            
            return {
                "ok": True,
                "stop": stop_info,
                "text": text
            }
        
        except Exception as e:
            logger.error(f"Error getting stop details: {e}")
            return {
                "ok": False,
                "error": str(e),
                "text": "Failed to fetch stop details"
            }
    
    async def find_stops_by_search_terms(self, search_terms: set) -> Dict[str, Any]:
        """
        Find stops matching any of the search terms.
        Uses bidirectional matching for flexibility.
        """
        try:
            if not search_terms:
                return {
                    "ok": True,
                    "count": 0,
                    "stops": [],
                    "text": "Please specify which stop you're looking for."
                }
            
            logger.info(f"Searching for stops matching terms: {search_terms}")
            
            # Fetch all stops
            params = {
                "api_key": self.mbta_api_key,
                "page[limit]": 500
            }
            
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{MBTA_BASE_URL}/stops",
                    params=params,
                    timeout=10
                )
                response.raise_for_status()
            
            all_stops = response.json().get("data", [])
            
            # Match stops using bidirectional matching
            matching_stops = []
            for stop in all_stops:
                stop_name = stop.get("attributes", {}).get("name", "").lower()
                stop_words = set(stop_name.split())
                
                # Check if any search term matches
                for search_term in search_terms:
                    # Bidirectional matching
                    if search_term in stop_name or any(
                        stop_word in search_term for stop_word in stop_words
                    ):
                        matching_stops.append(stop)
                        break
            
            # Remove duplicates
            seen = set()
            unique_stops = []
            for stop in matching_stops:
                stop_id = stop.get("id")
                if stop_id not in seen:
                    seen.add(stop_id)
                    unique_stops.append(stop)
            
            logger.info(f"Found {len(unique_stops)} stops matching search terms")
            
            if not unique_stops:
                return {
                    "ok": True,
                    "count": 0,
                    "stops": [],
                    "text": f"Sorry, I couldn't find stops matching '{', '.join(search_terms)}'. Please try a different search."
                }
            
            # Process stops
            processed_stops = []
            for stop in unique_stops[:20]:
                attributes = stop.get("attributes", {})
                stop_info = {
                    "id": stop.get("id"),
                    "name": attributes.get("name", "Unknown"),
                    "municipality": attributes.get("municipality"),
                    "wheelchair_accessible": attributes.get("wheelchair_boarding") == 1,
                    "address": attributes.get("address")
                }
                processed_stops.append(stop_info)
            
            # Format response
            text = f"🚉 Found {len(unique_stops)} stop(s) matching '{', '.join(search_terms)}':\n\n"
            for i, stop in enumerate(processed_stops[:10]):
                name = stop["name"]
                municipality = stop.get("municipality", "")
                wheelchair = " ♿" if stop.get("wheelchair_accessible") else ""
                
                stop_line = f"{i+1}. {name}"
                if municipality:
                    stop_line += f" ({municipality})"
                stop_line += wheelchair
                
                text += stop_line + "\n"
            
            if len(unique_stops) > 10:
                text += f"\n... and {len(unique_stops) - 10} more stops"
            
            return {
                "ok": True,
                "count": len(unique_stops),
                "stops": processed_stops,
                "text": text,
                "search_terms": list(search_terms)
            }
        
        except Exception as e:
            logger.error(f"Error searching stops: {e}")
            return {
                "ok": False,
                "error": str(e),
                "text": "An error occurred while searching for stops."
            }
    
    async def execute(self, context: RequestContext, event_queue: EventQueue):
        """
        Execute the stop finder agent.
        Intelligently handles route detection and stop searching.
        """
        try:
            # Extract message text
            message_text = ""
            for part in context.message.parts:
                if hasattr(part, 'root') and hasattr(part.root, 'text'):
                    message_text = part.root.text
                    break
                elif hasattr(part, 'text'):
                    message_text = part.text
                    break
            
            logger.info(f"📨 StopFinder received: '{message_text}'")
            
            # Check for route mention
            route = self.extract_route_from_query(message_text)
            
            if route:
                # Route-specific search
                logger.info(f"Processing route query: {route}")
                result = await self.find_stops(route=route)
            else:
                # Extract search terms
                search_terms = self.extract_search_terms(message_text)
                
                if search_terms:
                    # Search by terms
                    logger.info(f"Processing search query with terms: {search_terms}")
                    result = await self.find_stops_by_search_terms(search_terms)
                else:
                    # General query
                    logger.info("Processing general stop query")
                    result = await self.find_stops()
            
            # Extract text or create formatted response
            response_text = result.get("text", "Could not find stops")
            
            # Create and send response
            response_message = Message(
                message_id=str(uuid4()),
                parts=[TextPart(text=response_text)],
                role="agent"
            )
            
            await event_queue.enqueue_event(response_message)
            logger.info("✅ Stop finder response sent")
            
        except Exception as e:
            logger.error(f"Error in execute: {e}", exc_info=True)
            error_text = f"❌ An error occurred: {str(e)}"
            error_message = Message(
                message_id=str(uuid4()),
                parts=[TextPart(text=error_text)],
                role="agent"
            )
            await event_queue.enqueue_event(error_message)
    
    async def cancel(self, context: RequestContext, event_queue: EventQueue):
        """Cancel execution - not implemented"""
        raise NotImplementedError()


def main():
    load_dotenv()
    mbta_api_key = os.getenv("MBTA_API_KEY", "")
    
    # Define agent skills
    skills = [
        AgentSkill(
            id="stop_search",
            name="Stop Search",
            description="Searches for MBTA stops and stations by name",
            tags=["stops", "search", "discovery"],
            examples=["Find Park Street", "Where is Harvard?", "Show me Kendall station"]
        ),
        AgentSkill(
            id="route_filtering",
            name="Route Filtering",
            description="Lists all stops on a specific MBTA line",
            tags=["routes", "lines", "filtering"],
            examples=["Stops on Red Line", "All Blue Line stations", "Orange Line stops"]
        ),
        AgentSkill(
            id="accessibility_info",
            name="Accessibility Information",
            description="Provides wheelchair accessibility information for stops",
            tags=["accessibility", "wheelchair", "ada"],
            examples=["Which stops have wheelchair access?", "Accessible stations on Green Line"]
        ),
        AgentSkill(
            id="stop_details",
            name="Stop Details",
            description="Gets detailed information about a specific stop",
            tags=["details", "info", "address"],
            examples=["Details for Harvard Square", "Information about Park Street"]
        )
    ]
    
    # Create agent card
    agent_card = AgentCard(
        name="mbta-stopfinder",
        description="Comprehensive MBTA stop/station finder with route filtering, accessibility info, and location search",
        url="http://96.126.111.107:50053/",
        version="2.0.0",
        default_input_modes=["text"],
        default_output_modes=["text"],
        skills=skills,
        capabilities=AgentCapabilities(streaming=True)
    )
    
    # Create executor and server - FIXED: use agent_executor as positional argument
    executor = StopFinderExecutor(mbta_api_key)
    handler = DefaultRequestHandler(executor, task_store=InMemoryTaskStore())
    server = A2AStarletteApplication(agent_card=agent_card, http_handler=handler)
    app = server.build()
    
    logger.info("🚀 Enhanced StopFinder Agent v2.0 with Full Logic")
    logger.info("✅ Route detection and filtering")
    logger.info("✅ Advanced search term extraction")
    logger.info("✅ Bidirectional stop matching")
    logger.info("✅ Comprehensive stop details")
    logger.info("✅ Accessibility information")
    
    uvicorn.run(app, host="0.0.0.0", port=50053, log_level="info")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()