# agents/common/registry_client.py

"""
Registry Client for Agent Auto-Registration
Handles registration, heartbeat, and cleanup with NANDA Registry
"""

import os
import requests
import atexit
import logging
from typing import List, Optional
import time
from threading import Thread

logger = logging.getLogger(__name__)


class RegistryClient:
    """
    Handles agent registration and lifecycle with NANDA Registry
    
    Features:
    - Auto-registration on startup
    - Periodic heartbeat (alive status updates)
    - Graceful cleanup on shutdown
    - Retry logic for resilience
    """
    
    def __init__(self, registry_url: Optional[str] = None):
        self.registry_url = registry_url or os.getenv("REGISTRY_URL", "http://localhost:6900")
        self.agent_id = None
        self.agent_url = None
        self.heartbeat_thread = None
        self.should_run = False
        
        logger.info(f"Registry client initialized: {self.registry_url}")
    
    def register(
        self,
        agent_id: str,
        agent_url: str,
        api_url: str,
        capabilities: Optional[List[str]] = None,
        tags: Optional[List[str]] = None
    ):
        """
        Register agent with NANDA Registry
        
        Args:
            agent_id: Unique agent identifier (e.g., "mbta-alerts-agent")
            agent_url: Base URL where agent is accessible
            api_url: API endpoint URL
            capabilities: List of capabilities (e.g., ["alerts", "service-status"])
            tags: List of tags (e.g., ["mbta", "a2a", "real-time"])
        """
        self.agent_id = agent_id
        self.agent_url = agent_url
        
        try:
            # Step 1: Register basic info
            logger.info(f"📝 Registering {agent_id} with registry...")
            
            response = requests.post(
                f"{self.registry_url}/register",
                json={
                    "agent_id": agent_id,
                    "agent_url": agent_url,
                    "api_url": api_url
                },
                timeout=5
            )
            
            if response.status_code in [200, 201]:
                logger.info(f"✅ Registration successful: {agent_id}")
            else:
                logger.warning(f"⚠️  Registration returned {response.status_code}")
            
            # Step 2: Update status with capabilities and tags
            self.update_status(
                alive=True,
                capabilities=capabilities or [],
                tags=tags or []
            )
            
            # Step 3: Register cleanup handler
            atexit.register(self.mark_offline)
            
            # Step 4: Start heartbeat thread
            self.start_heartbeat()
            
            logger.info(f"✅ {agent_id} fully registered and heartbeat started")
            
        except requests.exceptions.RequestException as e:
            logger.error(f"❌ Registry registration failed: {e}")
            logger.info("Agent will continue running without registry")
    
    def update_status(
        self,
        alive: bool = True,
        capabilities: Optional[List[str]] = None,
        tags: Optional[List[str]] = None
    ):
        """Update agent status in registry"""
        if not self.agent_id:
            return
        
        try:
            response = requests.put(
                f"{self.registry_url}/agents/{self.agent_id}/status",
                json={
                    "alive": alive,
                    "capabilities": capabilities or [],
                    "tags": tags or []
                },
                timeout=5
            )
            
            if response.status_code == 200:
                status = "alive" if alive else "offline"
                logger.debug(f"✅ Status updated: {self.agent_id} → {status}")
            else:
                logger.debug(f"⚠️  Status update returned {response.status_code}")
                
        except requests.exceptions.RequestException as e:
            logger.debug(f"⚠️  Status update failed: {e}")
    
    def start_heartbeat(self, interval: int = 300):
        """
        Start background heartbeat thread
        
        Args:
            interval: Heartbeat interval in seconds (default: 5 minutes)
        """
        self.should_run = True
        
        def heartbeat_loop():
            while self.should_run:
                time.sleep(interval)
                if self.should_run:
                    logger.debug(f"💓 Heartbeat: {self.agent_id}")
                    self.update_status(alive=True)
        
        self.heartbeat_thread = Thread(target=heartbeat_loop, daemon=True)
        self.heartbeat_thread.start()
        logger.info(f"💓 Heartbeat started ({interval}s interval)")
    
    def stop_heartbeat(self):
        """Stop heartbeat thread"""
        self.should_run = False
        if self.heartbeat_thread:
            self.heartbeat_thread.join(timeout=5)
            logger.info("💓 Heartbeat stopped")
    
    def mark_offline(self):
        """Mark agent as offline (called on shutdown)"""
        if self.agent_id:
            logger.info(f"📤 Marking {self.agent_id} as offline...")
            self.stop_heartbeat()
            
            try:
                self.update_status(alive=False)
                logger.info(f"✅ {self.agent_id} marked offline")
            except Exception as e:
                logger.warning(f"⚠️  Failed to mark offline: {e}")


# Example usage:
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    
    # Test registration
    registry = RegistryClient("http://23.92.17.180:6900")
    registry.register(
        agent_id="test-agent",
        agent_url="http://localhost:9000",
        api_url="http://localhost:9000/api",
        capabilities=["test"],
        tags=["test", "example"]
    )
    
    print("Agent registered. Press Ctrl+C to exit...")
    
    try:
        import time
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down...")