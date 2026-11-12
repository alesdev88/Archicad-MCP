// IES Probe: a throwaway spike add-on.
//
// Answers one question: what does the public Archicad C++ API see of an
// Interactive Schedule (window type APIWind_IESCommonDrawingID)?
//
// Two entry points:
//   1. JSON add-on command IESProbe.InspectSchedule {navigatorItemGuid, tryWindow, maxTexts}
//      switches to the schedule's database (and optionally its window), lists
//      every element type it finds there and the content of text elements.
//   2. A Publisher format "IES Probe (JSON)" registered for schedule windows
//      only; when a Publisher set fires it, the same dump is written to the
//      output file, from inside Archicad's own publish of the schedule.

#include "APIEnvir.h"
#include "ACAPinc.h"

#include "DGImage.hpp"
#include "File.hpp"
#include "ObjectStateJSONConversion.hpp"


#define IESPROBE_ADDON_NAME		32000
#define IESPROBE_MIME_TYPE		"application/x-iesprobe-json"


namespace {

GS::UniString GuidStr (const API_Guid& guid)
{
	return APIGuidToString (guid);
}


GS::ObjectState DescribeDatabase (const API_DatabaseInfo& db)
{
	GS::ObjectState os;
	os.Add ("typeID", static_cast<Int32> (db.typeID));
	os.Add ("index", db.index);
	os.Add ("databaseUnId", GuidStr (db.databaseUnId.elemSetId));
	os.Add ("title", GS::UniString (db.title));
	os.Add ("name", GS::UniString (db.name));
	os.Add ("ref", GS::UniString (db.ref));
	os.Add ("linkedElement", GuidStr (db.linkedElement));
	return os;
}


// Lists every element type present in the current database, plus text contents.
GS::ObjectState DumpCurrentDatabase (Int32 maxTexts)
{
	GS::ObjectState os;

	API_DatabaseInfo current {};
	GSErrCode err = ACAPI_Database_GetCurrentDatabase (&current);
	os.Add ("getCurrentDatabaseErr", static_cast<Int32> (err));
	if (err == NoError)
		os.Add ("currentDatabase", DescribeDatabase (current));

	GS::Array<API_Guid> all;
	err = ACAPI_Element_GetElemList (API_ElemType (API_ZombieElemID), &all);
	os.Add ("allElementsErr", static_cast<Int32> (err));
	os.Add ("allElementsCount", static_cast<Int32> (all.GetSize ()));

	GS::Array<GS::ObjectState> types;
	for (Int32 t = API_FirstElemType; t <= API_LastElemType; ++t) {
		const API_ElemType elemType (static_cast<API_ElemTypeID> (t));
		GS::Array<API_Guid> guids;
		if (ACAPI_Element_GetElemList (elemType, &guids) != NoError || guids.IsEmpty ())
			continue;
		GS::UniString typeName;
		ACAPI_Element_GetElemTypeName (elemType, typeName);
		GS::ObjectState typeOs;
		typeOs.Add ("typeID", t);
		typeOs.Add ("typeName", typeName);
		typeOs.Add ("count", static_cast<Int32> (guids.GetSize ()));
		types.Push (typeOs);
	}
	os.Add ("elementTypes", types);

	GS::Array<API_Guid> texts;
	ACAPI_Element_GetElemList (API_ElemType (API_TextID), &texts);
	GS::Array<GS::ObjectState> textDump;
	for (UIndex i = 0; i < texts.GetSize () && static_cast<Int32> (i) < maxTexts; ++i) {
		API_Element elem {};
		elem.header.guid = texts[i];
		if (ACAPI_Element_Get (&elem) != NoError)
			continue;
		API_ElementMemo memo {};
		GS::UniString content;
		if (ACAPI_Element_GetMemo (texts[i], &memo, APIMemoMask_TextContent) == NoError && memo.textContent != nullptr)
			content = *memo.textContent;
		ACAPI_DisposeElemMemoHdls (&memo);
		GS::ObjectState textOs;
		textOs.Add ("guid", GuidStr (texts[i]));
		textOs.Add ("x", elem.text.loc.x);
		textOs.Add ("y", elem.text.loc.y);
		textOs.Add ("text", content);
		textDump.Push (textOs);
	}
	os.Add ("texts", textDump);
	return os;
}


GS::ObjectState DescribeCurrentWindow ()
{
	GS::ObjectState os;
	API_WindowInfo window {};
	GSErrCode err = ACAPI_Window_GetCurrentWindow (&window);
	os.Add ("getCurrentWindowErr", static_cast<Int32> (err));
	if (err == NoError)
		os.Add ("currentWindow", DescribeDatabase (window));
	return os;
}


class InspectScheduleCommand : public API_AddOnCommand {
public:
	GS::String GetName () const override { return "InspectSchedule"; }
	GS::String GetNamespace () const override { return "IESProbe"; }
	GS::Optional<GS::UniString> GetSchemaDefinitions () const override { return GS::NoValue; }
	GS::Optional<GS::UniString> GetInputParametersSchema () const override
	{
		return R"({
			"type": "object",
			"properties": {
				"navigatorItemGuid": { "type": "string" },
				"tryWindow": { "type": "boolean" },
				"maxTexts": { "type": "integer" }
			},
			"additionalProperties": false,
			"required": ["navigatorItemGuid"]
		})";
	}
	GS::Optional<GS::UniString> GetResponseSchema () const override { return GS::NoValue; }
	API_AddOnCommandExecutionPolicy GetExecutionPolicy () const override { return API_AddOnCommandExecutionPolicy::ScheduleForExecutionOnMainThread; }
	bool IsProcessWindowVisible () const override { return false; }
	void OnResponseValidationFailed (const GS::ObjectState&) const override {}

	GS::ObjectState Execute (const GS::ObjectState& parameters, GS::ProcessControl&) const override
	{
		GS::ObjectState result;

		GS::UniString guidString;
		parameters.Get ("navigatorItemGuid", guidString);
		bool tryWindow = false;
		parameters.Get ("tryWindow", tryWindow);
		Int32 maxTexts = 400;
		parameters.Get ("maxTexts", maxTexts);

		const API_Guid itemGuid = APIGuidFromString (guidString.ToCStr ().Get ());
		API_NavigatorItem item {};
		GSErrCode err = ACAPI_Navigator_GetNavigatorItem (&itemGuid, &item);
		result.Add ("getNavigatorItemErr", static_cast<Int32> (err));
		if (err != NoError)
			return result;

		GS::ObjectState itemOs;
		itemOs.Add ("name", GS::UniString (item.uName));
		itemOs.Add ("uiId", GS::UniString (item.uiId));
		itemOs.Add ("itemType", static_cast<Int32> (item.itemType));
		itemOs.Add ("mapId", static_cast<Int32> (item.mapId));
		itemOs.Add ("sourceGuid", GuidStr (item.sourceGuid));
		itemOs.Add ("db", DescribeDatabase (item.db));
		result.Add ("navigatorItem", itemOs);

		result.Add ("before", DescribeCurrentWindow ());

		// Route A: switch the current database, no window change.
		API_DatabaseInfo original {};
		ACAPI_Database_GetCurrentDatabase (&original);
		API_DatabaseInfo target = item.db;
		err = ACAPI_Database_ChangeCurrentDatabase (&target);
		GS::ObjectState routeA;
		routeA.Add ("changeCurrentDatabaseErr", static_cast<Int32> (err));
		if (err == NoError) {
			routeA.Add ("dump", DumpCurrentDatabase (maxTexts));
			ACAPI_Database_ChangeCurrentDatabase (&original);
		}
		result.Add ("routeChangeDatabase", routeA);

		// Route B: bring the schedule window to front, then dump what is current.
		if (tryWindow) {
			GS::ObjectState routeB;
			API_WindowInfo window = item.db;
			err = ACAPI_Window_ChangeWindow (&window);
			routeB.Add ("changeWindowErr", static_cast<Int32> (err));
			routeB.Add ("after", DescribeCurrentWindow ());
			if (err == NoError)
				routeB.Add ("dump", DumpCurrentDatabase (maxTexts));
			result.Add ("routeChangeWindow", routeB);
		}

		return result;
	}
};


GSErrCode SaveProbeFile (API_SaveMethod method, const char* path, API_UserData*, GS::UniString* reportStr)
{
	GS::ObjectState os;
	os.Add ("saveMethod", static_cast<Int32> (method));
	os.Add ("window", DescribeCurrentWindow ());
	os.Add ("dump", DumpCurrentDatabase (2000));

	GS::UniString json;
	GSErrCode err = JSON::CreateFromObjectState (os, json, true);
	if (err != NoError)
		return err;

	IO::File file (IO::Location (path), IO::File::Create);
	err = file.Open (IO::File::WriteEmptyMode);
	if (err != NoError) {
		if (reportStr != nullptr)
			*reportStr = "IES Probe could not open the output file.";
		return err;
	}
	const GS::String utf8 = json.ToCStr (CC_UTF8).Get ();
	err = file.WriteBin (utf8.ToCStr (), utf8.GetLength ());
	file.Close ();
	return err;
}

} // namespace


API_AddonType CheckEnvironment (API_EnvirParams* envir)
{
	RSGetIndString (&envir->addOnInfo.name,        IESPROBE_ADDON_NAME, 1, ACAPI_GetOwnResModule ());
	RSGetIndString (&envir->addOnInfo.description, IESPROBE_ADDON_NAME, 2, ACAPI_GetOwnResModule ());
	return APIAddon_Preload;
}


GSErrCode RegisterInterface (void)
{
	API_PublishFormatData formatData;
	formatData.mimeType = IESPROBE_MIME_TYPE;
	formatData.popUpText = "IES Probe (JSON)";
	formatData.fileExtText2D = "json";
	formatData.fileExtText3D = "json";
	formatData.windowTypes = { APIWind_IESCommonDrawingID };
	formatData.singleFile = false;
	formatData.iconID = DG::Icon::NoIcon;
	return ACAPI_AddOnIntegration_RegisterPublishFormat (formatData);
}


GSErrCode Initialize (void)
{
	GSErrCode err = ACAPI_AddOnIntegration_InstallPublisherSaveMethod (IESPROBE_MIME_TYPE, SaveProbeFile);
	DBASSERT (err == NoError);
	err |= ACAPI_AddOnAddOnCommunication_InstallAddOnCommandHandler (GS::NewOwned<InspectScheduleCommand> ());
	DBASSERT (err == NoError);
	return err;
}


GSErrCode FreeData (void)
{
	return NoError;
}
